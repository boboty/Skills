"""EFS-05 periodic expense accrual engine (professional module).

One call covers one *stable expense item* and one natural month. The item is an
explicit, versioned professional document with an explicit expense scope, a
start/end period, a frequency, an amount per occurrence, an expense account and
an accrual-liability account. The module computes the accrual for the current
month from that item plus a confirmed prior snapshot and the shared month-end
contexts.

The module deliberately never imports ``depreciation`` (EFS-02) or any other
professional module: it only reuses the accepted shared month-end assembly
(``month_end_assembly``), the snapshot file mechanism
(``month_end_snapshot``) and the common layer (``efs_core`` /
``month_end_result``).

Boundaries this module enforces, never silently repairs:

* Only ``ACCRUAL`` items are computed. ``PAYMENT`` and ``AMORTIZATION`` items
  are rejected so a payment or an amortization cannot be booked as an accrual.
* Only reversal policies that this module can honour are accepted. The module
  never emits an automatic reversal or offset; ``AUTO_NEXT_PERIOD`` is rejected
  and the professional result records ``reversalApplied: false``.
* A confirmed prior snapshot is mandatory. A missing predecessor, a predecessor
  that does not match the current schedule, a skipped month or a changed prior
  cumulative all block instead of being treated as zero.
* An item that changes any term either stops matching its prior snapshot
  (predecessor mismatch) or, when the change is only visible in the current
  review, the common layer's posted/conflict rules block it. Nothing is
  rewritten.
* When the current period is past ``endPeriod`` the schedule stops: the month
  produces a zero accrual and the snapshot content freezes the final cumulative
  (``status`` ``expired``).
"""

import decimal
from dataclasses import dataclass

import month_end_snapshot as snap
from efs_core import ids
from efs_core.amounts import (
    format_amount,
    parse_amount_text,
    quantize_amount,
    rounding_delta,
)
from efs_core.contexts import resolve_account
from efs_core.errors import (
    E_STRUCT_DUPLICATE,
    E_STRUCT_MISSING_FIELD,
    E_VERSION_UNSUPPORTED,
    EfsError,
    fail,
)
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

VERSION_ITEM = "efs/periodic-accrual-item/v1"
VERSION_POLICY = "efs/periodic-accrual-policy/v1"
VERSION_SOURCE = "efs/periodic-accrual-source/v1"
VERSION_RESULT = "efs/periodic-accrual-result/v1"

MODULE = "periodic-expense-accrual"
MODULE_VERSION = "1.0.0"
SOURCE_SYSTEM = "periodic-accrual-book"

# A payment or an amortization is a different business fact and is out of scope.
NATURES = ("ACCRUAL", "PAYMENT", "AMORTIZATION")
SUPPORTED_NATURES = ("ACCRUAL",)

FREQUENCY_MONTHS = {
    "MONTHLY": 1,
    "QUARTERLY": 3,
    "SEMIANNUAL": 6,
    "ANNUAL": 12,
}
FREQUENCIES = ("MONTHLY", "QUARTERLY", "SEMIANNUAL", "ANNUAL")

# ``NONE``/``MANUAL_ONLY`` are the only policies this module can honour; it
# never posts the reversal itself. ``AUTO_NEXT_PERIOD`` would require the module
# to emit an automatic reversal, so it is explicitly unsupported.
REVERSAL_POLICIES = ("NONE", "MANUAL_ONLY", "AUTO_NEXT_PERIOD")
SUPPORTED_REVERSAL_POLICIES = ("NONE", "MANUAL_ONLY")

STATUS_ACCRUED = "accrued"
STATUS_NOT_SCHEDULED = "not-scheduled"
STATUS_NOT_STARTED = "not-started"
STATUS_EXPIRED = "expired"

E_PERIODIC_ITEM_INVALID = "EFS_PERIODIC_ITEM_INVALID"
E_PERIODIC_TERM_INVALID = "EFS_PERIODIC_TERM_INVALID"
E_PERIODIC_POLICY_MISSING = "EFS_PERIODIC_POLICY_MISSING"
E_PERIODIC_POLICY_INVALID = "EFS_PERIODIC_POLICY_INVALID"
E_PERIODIC_NATURE_UNSUPPORTED = "EFS_PERIODIC_NATURE_UNSUPPORTED"
E_PERIODIC_FREQUENCY_UNSUPPORTED = "EFS_PERIODIC_FREQUENCY_UNSUPPORTED"
E_PERIODIC_REVERSAL_UNSUPPORTED = "EFS_PERIODIC_REVERSAL_UNSUPPORTED"
E_PERIODIC_ACCOUNT_INVALID = "EFS_PERIODIC_ACCOUNT_INVALID"
E_PERIODIC_AMOUNT_INVALID = "EFS_PERIODIC_AMOUNT_INVALID"
E_PERIODIC_PRIOR_MISSING = "EFS_PERIODIC_PRIOR_MISSING"
E_PERIODIC_PRIOR_MISMATCH = "EFS_PERIODIC_PRIOR_MISMATCH"
E_PERIODIC_SCHEDULE_MISMATCH = "EFS_PERIODIC_SCHEDULE_MISMATCH"
E_PERIODIC_STATE_INVALID = "EFS_PERIODIC_STATE_INVALID"


def _multiply(value, count):
    """Exact ``value * count`` with a locally derived precision."""
    precision = max(len(value.as_tuple().digits), 32) + 24
    context = decimal.Context(prec=precision, rounding=decimal.ROUND_HALF_UP)
    context.traps[decimal.InvalidOperation] = True
    context.traps[decimal.DivisionByZero] = True
    with decimal.localcontext(context):
        return value * decimal.Decimal(count)


def _plain(value):
    return format(value, "f")


@dataclass(frozen=True)
class PeriodicItem:
    """One stable expense item with an explicit accrual schedule.

    The item is the business object: it is versioned by ``revision`` and the
    counterparty-visible description is ``expenseScope``. All schedule terms
    are explicit; nothing is inferred from a name, a file path or a prior month.
    """

    company_id: str
    ledger_id: str
    currency: str
    module: str
    item_id: str
    revision: int
    expense_scope: str
    nature: str
    start_period: str
    end_period: str
    frequency: str
    amount_text: str
    amount: decimal.Decimal
    expense_account_code: str
    accrual_account_code: str
    reversal_policy: str
    policy_id: str
    policy_revision: int

    @classmethod
    def from_mapping(cls, obj, path="/item"):
        require_object(obj, path)
        required = (
            "schemaVersion",
            "companyId",
            "ledgerId",
            "currency",
            "module",
            "itemId",
            "revision",
            "expenseScope",
            "nature",
            "startPeriod",
            "endPeriod",
            "frequency",
            "amountPerOccurrence",
            "expenseAccountCode",
            "accrualAccountCode",
            "reversalPolicy",
            "policyId",
            "policyRevision",
        )
        check_fields(obj, required, path)
        if obj["schemaVersion"] != VERSION_ITEM:
            fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported item version")
        start_period = ids.require_id(obj["startPeriod"], path + "/startPeriod")
        end_period = ids.require_id(obj["endPeriod"], path + "/endPeriod")
        start_index = snap.month_index(start_period)
        end_index = snap.month_index(end_period)
        if end_index < start_index:
            fail(E_PERIODIC_TERM_INVALID, path + "/endPeriod", "endPeriod precedes startPeriod")
        amount_text = obj["amountPerOccurrence"]
        amount = parse_amount_text(amount_text, path + "/amountPerOccurrence")
        if amount <= 0:
            fail(
                E_PERIODIC_AMOUNT_INVALID,
                path + "/amountPerOccurrence",
                "the per-occurrence amount must be positive",
            )
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            item_id=ids.require_id(obj["itemId"], path + "/itemId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            expense_scope=require_text(obj["expenseScope"], path + "/expenseScope"),
            nature=require_enum(obj["nature"], NATURES, path + "/nature"),
            start_period=start_period,
            end_period=end_period,
            frequency=require_enum(obj["frequency"], FREQUENCIES, path + "/frequency"),
            amount_text=amount_text,
            amount=amount,
            expense_account_code=ids.require_id(
                obj["expenseAccountCode"], path + "/expenseAccountCode"
            ),
            accrual_account_code=ids.require_id(
                obj["accrualAccountCode"], path + "/accrualAccountCode"
            ),
            reversal_policy=require_enum(
                obj["reversalPolicy"], REVERSAL_POLICIES, path + "/reversalPolicy"
            ),
            policy_id=ids.require_id(obj["policyId"], path + "/policyId"),
            policy_revision=require_int(
                obj["policyRevision"], path + "/policyRevision", minimum=1
            ),
        )


@dataclass(frozen=True)
class PeriodicPolicy:
    """The module's own versioned configuration.

    It only decides which natures, frequencies and reversal policies the module
    is allowed to compute. It cannot widen the module's support: a policy that
    advertises an automatic reversal or a payment nature is itself rejected.
    """

    company_id: str
    ledger_id: str
    currency: str
    module: str
    policy_id: str
    revision: int
    supported_frequencies: tuple
    supported_natures: tuple
    supported_reversal_policies: tuple

    @classmethod
    def from_mapping(cls, obj, path="/policy"):
        require_object(obj, path)
        required = (
            "schemaVersion",
            "companyId",
            "ledgerId",
            "currency",
            "module",
            "policyId",
            "revision",
            "supportedFrequencies",
            "supportedNatures",
            "supportedReversalPolicies",
        )
        check_fields(obj, required, path)
        if obj["schemaVersion"] != VERSION_POLICY:
            fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported policy version")
        frequencies = _enum_set(
            obj["supportedFrequencies"], FREQUENCIES, path + "/supportedFrequencies"
        )
        natures = _enum_set(obj["supportedNatures"], NATURES, path + "/supportedNatures")
        reversals = _enum_set(
            obj["supportedReversalPolicies"],
            REVERSAL_POLICIES,
            path + "/supportedReversalPolicies",
        )
        for nature in natures:
            if nature not in SUPPORTED_NATURES:
                fail(
                    E_PERIODIC_POLICY_INVALID,
                    path + "/supportedNatures",
                    "the policy advertises a nature this module does not compute",
                )
        for reversal in reversals:
            if reversal not in SUPPORTED_REVERSAL_POLICIES:
                fail(
                    E_PERIODIC_POLICY_INVALID,
                    path + "/supportedReversalPolicies",
                    "the policy advertises a reversal this module cannot honour",
                )
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            policy_id=ids.require_id(obj["policyId"], path + "/policyId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            supported_frequencies=frequencies,
            supported_natures=natures,
            supported_reversal_policies=reversals,
        )


def _enum_set(value, choices, path):
    """Parse a non-empty, duplicate-free enum array and return a sorted tuple."""
    items = []
    seen = set()
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        choice = require_enum(raw, choices, item_path)
        if choice in seen:
            fail(E_STRUCT_DUPLICATE, item_path, "duplicate configuration value")
        seen.add(choice)
        items.append(choice)
    if not items:
        fail(E_STRUCT_MISSING_FIELD, path, "the configuration list must not be empty")
    return tuple(sorted(items))


class PeriodicSource(object):
    """Evidence-facing projection of the full professional source.

    The projection carries every field that can change the numbers (schedule,
    amount, accounts, reversal policy and the module policy) so a change always
    changes the input fingerprint and requires a new review. It carries no file
    path and no display-only value.
    """

    def __init__(self, item, policy, period_id):
        self.company_id = item.company_id
        self.ledger_id = item.ledger_id
        self.period_id = period_id
        self.source_system = SOURCE_SYSTEM
        self.source_id = item.item_id
        self.raw = {
            "schemaVersion": VERSION_SOURCE,
            "companyId": item.company_id,
            "ledgerId": item.ledger_id,
            "currency": item.currency,
            "module": item.module,
            "sourceSystem": SOURCE_SYSTEM,
            "sourceId": item.item_id,
            "periodId": period_id,
            "item": {
                "itemId": item.item_id,
                "revision": item.revision,
                "expenseScope": item.expense_scope,
                "nature": item.nature,
                "startPeriod": item.start_period,
                "endPeriod": item.end_period,
                "frequency": item.frequency,
                "amountPerOccurrence": _plain(item.amount),
                "expenseAccountCode": item.expense_account_code,
                "accrualAccountCode": item.accrual_account_code,
                "reversalPolicy": item.reversal_policy,
                "policyId": item.policy_id,
                "policyRevision": item.policy_revision,
            },
            "policy": {
                "policyId": policy.policy_id,
                "revision": policy.revision,
                "supportedFrequencies": list(policy.supported_frequencies),
                "supportedNatures": list(policy.supported_natures),
                "supportedReversalPolicies": list(policy.supported_reversal_policies),
            },
        }

    def to_dict(self):
        return self.raw


@dataclass(frozen=True)
class PeriodicOutcome:
    status: str
    amount_text: str
    raw_text: str
    delta_text: str
    slot: object
    per_occurrence_text: str
    cumulative_text: str
    occurrences_done: int
    remaining_occurrences: int
    total_occurrences: int
    content: dict
    professional: dict


def schedule_periods(start_period, end_period, frequency):
    """Return every scheduled occurrence period between start and end inclusive.

    This is the single schedule generator shared by the snapshot path and the
    batch entry; neither path is allowed to invent a different cadence.
    """
    interval = FREQUENCY_MONTHS[frequency]
    start_index = snap.month_index(start_period)
    end_index = snap.month_index(end_period)
    return [
        snap.period_from_index(index)
        for index in range(start_index, end_index + 1, interval)
    ]


def schedule_status(start_period, end_period, frequency, period_id):
    """Return the schedule status of one month without inventing a month."""
    index = snap.month_index(period_id)
    start = snap.month_index(start_period)
    end = snap.month_index(end_period)
    if index < start:
        return STATUS_NOT_STARTED
    if index > end:
        return STATUS_EXPIRED
    interval = FREQUENCY_MONTHS[frequency]
    if (index - start) % interval == 0:
        return STATUS_ACCRUED
    return STATUS_NOT_SCHEDULED


def schedule_occurrences_through(start_period, end_period, frequency, period_id):
    """Number of scheduled occurrences in ``[startPeriod, period_id]``.

    This is the authoritative continuity counter: at period ``P`` a confirmed
    snapshot must record exactly this many completed occurrences (or one fewer
    before the current accrual is added).
    """
    index = snap.month_index(period_id)
    start = snap.month_index(start_period)
    end = snap.month_index(end_period)
    if index < start:
        return 0
    if index > end:
        return len(schedule_periods(start_period, end_period, frequency))
    interval = FREQUENCY_MONTHS[frequency]
    return (index - start) // interval + 1


def occurrence_periods(item):
    """Return every scheduled occurrence period of one item."""
    return schedule_periods(item.start_period, item.end_period, item.frequency)


def status_for(item, period_id):
    """Return the schedule status of one month for one item."""
    return schedule_status(
        item.start_period, item.end_period, item.frequency, period_id
    )


def occurrences_through(item, period_id):
    """Number of scheduled occurrences of one item through ``period_id``."""
    return schedule_occurrences_through(
        item.start_period, item.end_period, item.frequency, period_id
    )


def _check_identity(item, policy, company, chart, period):
    if item.company_id != company.company_id or item.ledger_id != company.ledger_id:
        fail(E_PERIODIC_STATE_INVALID, "/item", "the item belongs to another company or ledger")
    if item.currency != company.currency:
        fail(E_PERIODIC_STATE_INVALID, "/item/currency", "the item currency differs")
    if item.module != MODULE:
        fail(E_PERIODIC_STATE_INVALID, "/item/module", "the item module is not periodic accrual")
    if policy.company_id != company.company_id or policy.ledger_id != company.ledger_id:
        fail(E_PERIODIC_POLICY_MISSING, "/policy", "the policy belongs to another company or ledger")
    if policy.currency != company.currency or policy.module != MODULE:
        fail(E_PERIODIC_POLICY_MISSING, "/policy", "the policy currency or module differs")
    if item.policy_id != policy.policy_id or item.policy_revision != policy.revision:
        fail(
            E_PERIODIC_POLICY_MISSING,
            "/item/policyId",
            "the referenced policy version is not the supplied one",
        )
    if chart.period_id != period.period_id:
        fail(E_PERIODIC_STATE_INVALID, "/chart/periodId", "the chart snapshot is for another period")


def _check_supported(item, policy):
    if item.nature not in SUPPORTED_NATURES:
        fail(
            E_PERIODIC_NATURE_UNSUPPORTED,
            "/item/nature",
            "payment and amortization items are not periodic accruals",
        )
    if item.nature not in policy.supported_natures:
        fail(
            E_PERIODIC_POLICY_INVALID,
            "/item/nature",
            "the policy does not support the item nature",
        )
    if item.frequency not in policy.supported_frequencies:
        fail(
            E_PERIODIC_FREQUENCY_UNSUPPORTED,
            "/item/frequency",
            "the policy does not support the item frequency",
        )
    if item.reversal_policy not in SUPPORTED_REVERSAL_POLICIES:
        fail(
            E_PERIODIC_REVERSAL_UNSUPPORTED,
            "/item/reversalPolicy",
            "this module never posts an automatic reversal or offset",
        )
    if item.reversal_policy not in policy.supported_reversal_policies:
        fail(
            E_PERIODIC_POLICY_INVALID,
            "/item/reversalPolicy",
            "the policy does not support the item reversal policy",
        )


def _check_accounts(item, chart):
    if item.expense_account_code == item.accrual_account_code:
        fail(
            E_PERIODIC_ACCOUNT_INVALID,
            "/item/accrualAccountCode",
            "the expense and accrual accounts must differ",
        )
    resolve_account(chart, item.expense_account_code, "/item/expenseAccountCode")
    resolve_account(chart, item.accrual_account_code, "/item/accrualAccountCode")


def opening_content(item, accounting_policy, opening_period):
    """Build the schedule-consistent content for an explicit opening baseline.

    Callers must confirm this content externally; the module never derives a
    baseline from a missing file or from the current month. The content is the
    same opaque shape a monthly snapshot uses, so the first monthly run can
    validate it with the same continuity checks.
    """
    scale = accounting_policy.scale
    per_occurrence = quantize_amount(
        item.amount, scale, accounting_policy.rounding, "/item/amountPerOccurrence"
    )
    periods = occurrence_periods(item)
    done = occurrences_through(item, opening_period)
    cumulative = _multiply(per_occurrence, done)
    return _content(
        item,
        scale,
        len(periods),
        done,
        cumulative,
        status_for(item, opening_period),
        periods,
    )


def _content(
    item,
    scale,
    total,
    done,
    cumulative,
    status,
    periods,
):
    return {
        "itemId": item.item_id,
        "itemRevision": item.revision,
        "expenseScope": item.expense_scope,
        "nature": item.nature,
        "startPeriod": item.start_period,
        "endPeriod": item.end_period,
        "frequency": item.frequency,
        "intervalMonths": FREQUENCY_MONTHS[item.frequency],
        "amountPerOccurrence": _plain(item.amount),
        "expenseAccountCode": item.expense_account_code,
        "accrualAccountCode": item.accrual_account_code,
        "reversalPolicy": item.reversal_policy,
        "policyId": item.policy_id,
        "policyRevision": item.policy_revision,
        "scale": scale,
        "totalOccurrences": total,
        "occurrencesDone": done,
        "cumulativeAccrued": format_amount(cumulative, scale),
        "remainingOccurrences": total - done,
        "lastOccurrencePeriod": periods[done - 1] if done > 0 else None,
        "nextOccurrencePeriod": periods[done] if done < total else None,
        "status": status,
    }


def _validate_prior(prior, item, scale, per_occurrence, periods):
    """Require the predecessor to be a schedule-consistent version of the item.

    Any changed term, a skipped occurrence, an accumulated amount that does not
    match the schedule, or a wrong status blocks. The predecessor is evidence
    of continuity; it is never adjusted in place.
    """
    if prior is None:
        fail(
            E_PERIODIC_PRIOR_MISSING,
            "/snapshot",
            "a confirmed prior snapshot is required; a missing file is not zero",
        )
    content = prior.content
    path = "/snapshot/content"
    require_object(content, path)
    required = (
        "itemId",
        "itemRevision",
        "expenseScope",
        "nature",
        "startPeriod",
        "endPeriod",
        "frequency",
        "intervalMonths",
        "amountPerOccurrence",
        "expenseAccountCode",
        "accrualAccountCode",
        "reversalPolicy",
        "policyId",
        "policyRevision",
        "scale",
        "totalOccurrences",
        "occurrencesDone",
        "cumulativeAccrued",
        "remainingOccurrences",
        "lastOccurrencePeriod",
        "nextOccurrencePeriod",
        "status",
    )
    check_fields(content, required, path)
    checks = (
        ("itemId", content["itemId"], item.item_id),
        ("itemRevision", content["itemRevision"], item.revision),
        ("expenseScope", content["expenseScope"], item.expense_scope),
        ("nature", content["nature"], item.nature),
        ("startPeriod", content["startPeriod"], item.start_period),
        ("endPeriod", content["endPeriod"], item.end_period),
        ("frequency", content["frequency"], item.frequency),
        ("intervalMonths", content["intervalMonths"], FREQUENCY_MONTHS[item.frequency]),
        ("amountPerOccurrence", content["amountPerOccurrence"], _plain(item.amount)),
        ("expenseAccountCode", content["expenseAccountCode"], item.expense_account_code),
        ("accrualAccountCode", content["accrualAccountCode"], item.accrual_account_code),
        ("reversalPolicy", content["reversalPolicy"], item.reversal_policy),
        ("policyId", content["policyId"], item.policy_id),
        ("policyRevision", content["policyRevision"], item.policy_revision),
        ("scale", content["scale"], scale),
        ("totalOccurrences", content["totalOccurrences"], len(periods)),
    )
    for field, actual, expected in checks:
        if actual != expected:
            fail(
                E_PERIODIC_PRIOR_MISMATCH,
                "%s/%s" % (path, field),
                "the prior snapshot does not match the current item",
            )
    done = require_int(content["occurrencesDone"], path + "/occurrencesDone", minimum=0)
    if done > len(periods):
        fail(E_PERIODIC_PRIOR_MISMATCH, path + "/occurrencesDone", "too many occurrences recorded")
    expected_done = occurrences_through(item, prior.period_id)
    if done != expected_done:
        fail(
            E_PERIODIC_SCHEDULE_MISMATCH,
            path + "/occurrencesDone",
            "the prior snapshot does not match the derived schedule",
        )
    cumulative = parse_amount_text(content["cumulativeAccrued"], path + "/cumulativeAccrued")
    expected_cumulative = _multiply(per_occurrence, done)
    if cumulative != expected_cumulative:
        fail(
            E_PERIODIC_PRIOR_MISMATCH,
            path + "/cumulativeAccrued",
            "the prior cumulative does not follow the schedule",
        )
    remaining = require_int(
        content["remainingOccurrences"], path + "/remainingOccurrences", minimum=0
    )
    if remaining != len(periods) - done:
        fail(
            E_PERIODIC_PRIOR_MISMATCH,
            path + "/remainingOccurrences",
            "the prior remaining occurrences are inconsistent",
        )
    expected_last = periods[done - 1] if done > 0 else None
    if content["lastOccurrencePeriod"] != expected_last:
        fail(
            E_PERIODIC_PRIOR_MISMATCH,
            path + "/lastOccurrencePeriod",
            "the prior last occurrence is inconsistent",
        )
    expected_next = periods[done] if done < len(periods) else None
    if content["nextOccurrencePeriod"] != expected_next:
        fail(
            E_PERIODIC_PRIOR_MISMATCH,
            path + "/nextOccurrencePeriod",
            "the prior next occurrence is inconsistent",
        )
    expected_status = status_for(item, prior.period_id)
    if content["status"] != expected_status:
        fail(
            E_PERIODIC_PRIOR_MISMATCH,
            path + "/status",
            "the prior status is inconsistent with the schedule",
        )


def compute_periodic(item, policy, company, accounting_policy, chart, period, prior):
    """Compute one month of a periodic expense accrual for one stable item."""
    _check_identity(item, policy, company, chart, period)
    _check_supported(item, policy)
    scale = accounting_policy.scale
    per_occurrence = quantize_amount(
        item.amount, scale, accounting_policy.rounding, "/item/amountPerOccurrence"
    )
    if per_occurrence <= 0:
        fail(
            E_PERIODIC_AMOUNT_INVALID,
            "/item/amountPerOccurrence",
            "the per-occurrence amount quantizes to zero at the policy scale",
        )
    _check_accounts(item, chart)
    periods = occurrence_periods(item)
    _validate_prior(prior, item, scale, per_occurrence, periods)

    prior_content = prior.content
    prior_done = require_int(prior_content["occurrencesDone"], "/snapshot/content/occurrencesDone")
    prior_cumulative = parse_amount_text(
        prior_content["cumulativeAccrued"], "/snapshot/content/cumulativeAccrued"
    )
    current = period.period_id
    status = status_for(item, current)
    done = occurrences_through(item, current)
    if status == STATUS_ACCRUED:
        if done != prior_done + 1:
            fail(
                E_PERIODIC_SCHEDULE_MISMATCH,
                "/snapshot/content/occurrencesDone",
                "the current occurrence does not continue the schedule",
            )
        amount = per_occurrence
        cumulative = prior_cumulative + amount
    else:
        if done != prior_done:
            fail(
                E_PERIODIC_SCHEDULE_MISMATCH,
                "/snapshot/content/occurrencesDone",
                "the current month does not continue the schedule",
            )
        amount = quantize_amount(
            decimal.Decimal(0), scale, accounting_policy.rounding, "/detail/amount"
        )
        cumulative = prior_cumulative

    content = _content(item, scale, len(periods), done, cumulative, status, periods)
    remaining = len(periods) - done
    if status == STATUS_ACCRUED:
        amount_text = format_amount(amount, scale)
        raw_text = item.amount_text
        delta_text = rounding_delta(amount, item.amount)
        slot = "accrual"
    else:
        amount_text = format_amount(amount, scale)
        raw_text = "0"
        delta_text = "0"
        slot = None
    professional = _build_professional(
        item,
        policy,
        period,
        prior,
        prior_content,
        periods,
        status,
        amount_text,
        per_occurrence,
        cumulative,
        done,
        scale,
    )
    return PeriodicOutcome(
        status=status,
        amount_text=amount_text,
        raw_text=raw_text,
        delta_text=delta_text,
        slot=slot,
        per_occurrence_text=format_amount(per_occurrence, scale),
        cumulative_text=format_amount(cumulative, scale),
        occurrences_done=done,
        remaining_occurrences=remaining,
        total_occurrences=len(periods),
        content=content,
        professional=professional,
    )


def _build_professional(
    item,
    policy,
    period,
    prior,
    prior_content,
    periods,
    status,
    amount_text,
    per_occurrence,
    cumulative,
    done,
    scale,
):
    return {
        "schemaVersion": VERSION_RESULT,
        "companyId": item.company_id,
        "ledgerId": item.ledger_id,
        "currency": item.currency,
        "module": item.module,
        "moduleVersion": MODULE_VERSION,
        "objectId": item.item_id,
        "periodId": period.period_id,
        "item": {
            "itemId": item.item_id,
            "revision": item.revision,
            "expenseScope": item.expense_scope,
            "nature": item.nature,
            "startPeriod": item.start_period,
            "endPeriod": item.end_period,
            "frequency": item.frequency,
            "amountPerOccurrence": _plain(item.amount),
            "expenseAccountCode": item.expense_account_code,
            "accrualAccountCode": item.accrual_account_code,
            "reversalPolicy": item.reversal_policy,
            "policyId": item.policy_id,
            "policyRevision": item.policy_revision,
        },
        "policy": {
            "policyId": policy.policy_id,
            "revision": policy.revision,
            "supportedFrequencies": list(policy.supported_frequencies),
            "supportedNatures": list(policy.supported_natures),
            "supportedReversalPolicies": list(policy.supported_reversal_policies),
        },
        "prior": {
            "periodId": prior.period_id,
            "snapshotSha256": prior.sha256,
            "occurrencesDone": prior_content["occurrencesDone"],
            "cumulativeAccrued": prior_content["cumulativeAccrued"],
        },
        "schedule": {
            "startPeriod": item.start_period,
            "endPeriod": item.end_period,
            "frequency": item.frequency,
            "intervalMonths": FREQUENCY_MONTHS[item.frequency],
            "totalOccurrences": len(periods),
            "occurrencePeriods": list(periods),
            "currentStatus": status,
            "lastOccurrencePeriod": periods[done - 1] if done > 0 else None,
            "nextOccurrencePeriod": periods[done] if done < len(periods) else None,
        },
        "computation": {
            "perOccurrenceAmount": format_amount(per_occurrence, scale),
            "periodAccrual": amount_text,
            "cumulativeAccrued": format_amount(cumulative, scale),
            "occurrencesDone": done,
            "remainingOccurrences": len(periods) - done,
            "scale": scale,
            "reversalPolicy": item.reversal_policy,
            "reversalApplied": False,
        },
        "status": status,
        "issues": [],
    }


def validate_result(
    outcome,
    company,
    accounting_policy,
    chart,
    period,
    item,
    binding,
    business,
    execution_id,
):
    """Build the candidate detail/voucher from an already computed outcome."""
    if outcome.status != STATUS_ACCRUED:
        detail = Detail(
            "no-accrual", outcome.raw_text, outcome.amount_text, outcome.delta_text, None
        )
        return (detail,), (), outcome
    detail = Detail("d1", outcome.raw_text, outcome.amount_text, outcome.delta_text, outcome.slot)
    entries = (
        Entry(item.expense_account_code, "debit", outcome.amount_text),
        Entry(item.accrual_account_code, "credit", outcome.amount_text),
    )
    voucher = build_candidate_voucher(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        period.end_date.isoformat(),
        company.currency,
        item.module,
        SOURCE_SYSTEM,
        item.item_id,
        business,
        execution_id,
        outcome.slot,
        "周期性费用计提 " + item.item_id,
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
        expected_module=item.module,
        expected_source_system=SOURCE_SYSTEM,
        expected_source_id=item.item_id,
    )
    return (detail,), (voucher,), outcome


def make_compute(item, policy, prior):
    """Return a month_end_result compute hook and a holder for the outcome."""
    holder = {}

    def compute(ctx):
        try:
            outcome = compute_periodic(
                item, policy, ctx.company, ctx.policy, ctx.chart, ctx.period, prior
            )
            details, candidates, outcome = validate_result(
                outcome,
                ctx.company,
                ctx.policy,
                ctx.chart,
                ctx.period,
                item,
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
        if outcome.status == STATUS_ACCRUED:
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

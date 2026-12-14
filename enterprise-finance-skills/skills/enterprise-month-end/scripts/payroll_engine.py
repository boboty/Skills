"""EFS-04 payroll and employer-contribution accrual engine.

The engine is intentionally a thin assembly over the EFS-01 month-end
machinery: it delegates the business identity, evidence digests, review
eligibility, history chain and duplicate/conflict/replace decision to
``month_end_result._analyze`` and constructs the final envelope with
``month_end_result._build_result``.  It does not re-implement or loosen the
re-run protection.

What the module adds is only the payroll calculation and its controls:

* aggregate confirmed fictional amounts by department, expense nature and an
  explicit expense account;
* accrue gross wages and the employer-borne social-insurance / housing-fund
  contributions as balanced candidate vouchers;
* present the personal-borne portion only in the calculation details (slot
  omitted) so it adds no cost and never becomes a candidate or posting
  proposal;
* block an unconfirmed source, an unusable account mapping, a contradictory
  row or a closed period.

Nothing here posts, pays, computes individual income tax, or derives a
social-insurance rate or base.  The result is a candidate set for external
review.
"""

import decimal
import os
import sys
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import month_end_result as mer  # noqa: E402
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
from efs_core.contexts import check_contexts, resolve_account  # noqa: E402
from efs_core.errors import E_PERIOD_CLOSED, EfsError, fail  # noqa: E402
from efs_core.fields import require_uuid4  # noqa: E402
from efs_core.identity import (  # noqa: E402
    build_evidence,
    business_id,
    input_sha256,
    output_sha256,
)
from efs_core.voucher import (  # noqa: E402
    Entry,
    build_candidate_voucher,
    validate_voucher_against_context,
)
from payroll_source import (  # noqa: E402
    COMPONENTS,
    SLOT_EMPLOYER,
    SLOT_WAGES,
    PayrollConfirmation,
)

MODULE = "payroll-accrual"
MODULE_VERSION = "1.0.0"

E_SOURCE_UNCONFIRMED = "PAYROLL_SOURCE_UNCONFIRMED"
E_CONFIRMATION_MISMATCH = "PAYROLL_CONFIRMATION_MISMATCH"
E_ACCOUNT_UNMAPPED = "PAYROLL_ACCOUNT_UNMAPPED"
E_ACCOUNT_CONFLICT = "PAYROLL_ACCOUNT_CONFLICT"
E_CHART_MISMATCH = "PAYROLL_CHART_MISMATCH"
E_PERSONAL_EXCEEDS_GROSS = "PAYROLL_PERSONAL_EXCEEDS_GROSS"
E_ROW_EMPTY = "PAYROLL_ROW_EMPTY"
E_ZERO_ACCRUAL = "PAYROLL_ZERO_ACCRUAL"

_ZERO = decimal.Decimal(0)

_COMPONENT_SLOT = {
    "gross": SLOT_WAGES,
    "employer-si": SLOT_EMPLOYER,
    "employer-hf": SLOT_EMPLOYER,
    "personal-si": None,
    "personal-hf": None,
}

# The lexical input field that carries each component.  Both entry paths use
# the same names, so a row can be normalised once and quantized by one shared
# routine instead of two subtly different loops.
COMPONENT_FIELDS = {
    "gross": "grossWages",
    "employer-si": "employerSocialInsurance",
    "employer-hf": "employerHousingFund",
    "personal-si": "personalSocialInsurance",
    "personal-hf": "personalHousingFund",
}


class _Computation:
    __slots__ = ("details", "candidates", "issues", "warning")

    def __init__(self, details=(), candidates=(), issues=(), warning=None):
        self.details = tuple(details)
        self.candidates = tuple(candidates)
        self.issues = tuple(issues)
        self.warning = warning


def _add(mapping, key, value, path):
    mapping[key] = sum_decimals([mapping.get(key, _ZERO), value], path)


class ComponentDetail:
    """One quantized payroll component, shared by both entry paths.

    ``row_index`` keeps the source row so a caller can drop every component of
    a blocked row without re-parsing the input.
    """

    __slots__ = (
        "row_index",
        "component",
        "department_id",
        "department_name",
        "expense_nature",
        "expense_account_code",
        "raw_amount",
        "amount",
        "rounding_delta",
        "detail_id",
    )

    def __init__(
        self,
        row_index,
        component,
        department_id,
        department_name,
        expense_nature,
        expense_account_code,
        raw_amount,
        amount,
        rounding_delta_text,
        detail_id,
    ):
        self.row_index = row_index
        self.component = component
        self.department_id = department_id
        self.department_name = department_name
        self.expense_nature = expense_nature
        self.expense_account_code = expense_account_code
        self.raw_amount = raw_amount
        self.amount = amount
        self.rounding_delta = rounding_delta_text
        self.detail_id = detail_id

    def slot(self):
        return _COMPONENT_SLOT[self.component]


class ComponentComputation:
    """The single deterministic payroll aggregation used by both entries."""

    __slots__ = ("details", "issues", "totals", "expense_gross", "expense_employer")

    def __init__(
        self,
        details=(),
        issues=(),
        totals=None,
        expense_gross=None,
        expense_employer=None,
    ):
        self.details = tuple(details)
        self.issues = tuple(issues)
        self.totals = dict(totals or {})
        self.expense_gross = dict(expense_gross or {})
        self.expense_employer = dict(expense_employer or {})


def compute_payroll_components(rows, scale, rounding, path_prefix="/allocations"):
    """Quantize every applicable component of normalised payroll rows.

    ``rows`` is a sequence of mappings with ``department_id``,
    ``department_name``, ``expense_nature``, ``expense_account_code`` and an
    ``amounts`` mapping of ``component -> lexical amount string``.  A component
    that is absent from ``amounts`` does not participate at all: it is never
    interpreted as zero.  That is how the batch path represents an explicitly
    inapplicable housing fund without inventing an amount.

    This is the single rounding and detail-id implementation.  The month-end
    shell and the batch entry both call it, so their totals cannot drift.
    ``issues`` is a tuple of ``(code, path, message)``; the caller decides
    whether they block the whole batch or only the offending row.
    """
    details = []
    issues = []
    gross_total = _ZERO
    employer_si_total = _ZERO
    employer_hf_total = _ZERO
    personal_si_total = _ZERO
    personal_hf_total = _ZERO
    expense_gross = {}
    expense_employer = {}
    for index, row in enumerate(rows):
        path = "%s/%d" % (path_prefix, index)
        amounts = row["amounts"]
        values = {}
        for component in COMPONENTS:
            if component not in amounts:
                continue
            values[component] = parse_amount_text(
                amounts[component], path + "/" + COMPONENT_FIELDS[component]
            )
        gross_raw = values.get("gross", _ZERO)
        employer_raw = sum_decimals(
            [values.get("employer-si", _ZERO), values.get("employer-hf", _ZERO)],
            path,
        )
        personal_raw = sum_decimals(
            [values.get("personal-si", _ZERO), values.get("personal-hf", _ZERO)],
            path,
        )
        if sum_decimals([gross_raw, employer_raw, personal_raw], path) == 0:
            issues.append(
                (E_ROW_EMPTY, path, "an allocation row carries no amount")
            )
        if personal_raw > gross_raw:
            issues.append(
                (
                    E_PERSONAL_EXCEEDS_GROSS,
                    path,
                    "the personal-borne portion exceeds the confirmed gross wage",
                )
            )
        account = row["expense_account_code"]
        for component in COMPONENTS:
            value = values.get(component)
            if value is None or value == 0:
                continue
            amount = quantize_amount(value, scale, rounding, path)
            details.append(
                ComponentDetail(
                    index,
                    component,
                    row["department_id"],
                    row.get("department_name"),
                    row["expense_nature"],
                    account,
                    amounts[component],
                    format_amount(amount, scale),
                    rounding_delta(amount, value),
                    "payroll:%s:%s:%s"
                    % (component, row["department_id"], row["expense_nature"]),
                )
            )
            if component == "gross":
                gross_total = sum_decimals([gross_total, amount], "/")
                if amount > 0:
                    _add(expense_gross, account, amount, "/")
            elif component == "employer-si":
                employer_si_total = sum_decimals(
                    [employer_si_total, amount], "/"
                )
                if amount > 0:
                    _add(expense_employer, account, amount, "/")
            elif component == "employer-hf":
                employer_hf_total = sum_decimals(
                    [employer_hf_total, amount], "/"
                )
                if amount > 0:
                    _add(expense_employer, account, amount, "/")
            elif component == "personal-si":
                personal_si_total = sum_decimals(
                    [personal_si_total, amount], "/"
                )
            else:
                personal_hf_total = sum_decimals(
                    [personal_hf_total, amount], "/"
                )
    totals = {
        "gross": gross_total,
        "employer_si": employer_si_total,
        "employer_hf": employer_hf_total,
        "employer_total": sum_decimals(
            [employer_si_total, employer_hf_total], "/"
        ),
        "personal_si": personal_si_total,
        "personal_hf": personal_hf_total,
    }
    return ComponentComputation(
        details=details,
        issues=issues,
        totals=totals,
        expense_gross=expense_gross,
        expense_employer=expense_employer,
    )


def _confirmation_issues(binding, source, confirmation, business, review, started_at):
    """Return blocking issues for the external confirmation of this source."""
    issues = []
    entry_id = source.confirmation_ref.id
    entry_path = "/payrollEvidence/%s" % entry_id
    if confirmation is None:
        issues.append(
            mer.Issue(
                E_SOURCE_UNCONFIRMED,
                "blocking",
                "/source/confirmationRef",
                "the payroll source has no matching external confirmation",
            )
        )
        return tuple(issues)
    if sha256_hex(confirmation.to_dict()) != source.confirmation_ref.sha256:
        issues.append(
            mer.Issue(
                E_SOURCE_UNCONFIRMED,
                "blocking",
                "/source/confirmationRef",
                "the supplied confirmation does not match the source reference",
            )
        )
        return tuple(issues)
    expected = (
        ("companyId", confirmation.company_id, binding.company_id),
        ("ledgerId", confirmation.ledger_id, binding.ledger_id),
        ("businessId", confirmation.business_id, business),
        ("periodId", confirmation.period_id, source.period_id),
        ("sourceSystem", confirmation.source_system, source.source_system),
        ("sourceId", confirmation.source_id, source.source_id),
        ("sourceRevision", confirmation.source_revision, source.source_revision),
    )
    for field, actual, wanted in expected:
        if actual != wanted:
            issues.append(
                mer.Issue(
                    E_CONFIRMATION_MISMATCH,
                    "blocking",
                    entry_path + "/" + field,
                    "the confirmation does not belong to this payroll source",
                )
            )
    if confirmation.source_content_sha256 != source.content_sha256():
        issues.append(
            mer.Issue(
                E_CONFIRMATION_MISMATCH,
                "blocking",
                entry_path + "/sourceContentSha256",
                "the confirmation covers different calculation content",
            )
        )
    confirmed_at = ids.parse_timestamp(
        confirmation.confirmed_at, entry_path + "/confirmedAt"
    )
    if confirmed_at > ids.parse_timestamp(review.as_of, "/review/asOf"):
        issues.append(
            mer.Issue(
                E_CONFIRMATION_MISMATCH,
                "blocking",
                entry_path + "/confirmedAt",
                "the confirmation is later than the review asOf",
            )
        )
    if confirmed_at > ids.parse_timestamp(started_at, "/executionRecord/startedAt"):
        issues.append(
            mer.Issue(
                E_CONFIRMATION_MISMATCH,
                "blocking",
                entry_path + "/confirmedAt",
                "the confirmation is later than the execution start",
            )
        )
    return tuple(issues)


def _check_account(chart, code, path, issues):
    try:
        resolve_account(chart, code, path)
    except EfsError:
        issues.append(
            mer.Issue(
                E_ACCOUNT_UNMAPPED,
                "blocking",
                path,
                "the account is not present, enabled and postable in the chart snapshot",
            )
        )


def _compute(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    business,
    execution_id,
    voucher_date,
    financial_status,
):
    """Validate and compute payroll details and candidate vouchers."""
    issues = []
    mapping = source.account_mapping
    if mapping.chart_id != chart.chart_id or mapping.chart_revision != chart.revision:
        issues.append(
            mer.Issue(
                E_CHART_MISMATCH,
                "blocking",
                "/source/accountMapping",
                "the account mapping is not bound to the current chart snapshot",
            )
        )
    payable_pairs = mapping.payable_pairs()
    for field, code in payable_pairs:
        _check_account(
            chart, code, "/source/accountMapping/" + field, issues
        )
    for index, allocation in enumerate(source.allocations):
        _check_account(
            chart,
            allocation.expense_account_code,
            "/source/allocations/%d/expenseAccountCode" % index,
            issues,
        )
    payable_codes = [code for _, code in payable_pairs]
    if len(set(payable_codes)) != len(payable_codes):
        issues.append(
            mer.Issue(
                E_ACCOUNT_CONFLICT,
                "blocking",
                "/source/accountMapping",
                "the five payable accounts must be distinct",
            )
        )
    expense_codes = {
        allocation.expense_account_code for allocation in source.allocations
    }
    if expense_codes.intersection(payable_codes):
        issues.append(
            mer.Issue(
                E_ACCOUNT_CONFLICT,
                "blocking",
                "/source/accountMapping",
                "an expense account must not also be a payable account",
            )
        )
    rows = [
        {
            "department_id": allocation.department_id,
            "department_name": allocation.department_name,
            "expense_nature": allocation.expense_nature,
            "expense_account_code": allocation.expense_account_code,
            "amounts": dict(allocation.amounts()),
        }
        for allocation in source.allocations
    ]
    computation = compute_payroll_components(
        rows, policy.scale, policy.rounding, "/source/allocations"
    )
    for code, path, message in computation.issues:
        issues.append(mer.Issue(code, "blocking", mer._issue_path(path), message))
    if issues:
        return _Computation(issues=tuple(issues))

    totals = computation.totals
    expense_gross = computation.expense_gross
    expense_employer = computation.expense_employer
    gross_total = totals["gross"]
    employer_si_total = totals["employer_si"]
    employer_hf_total = totals["employer_hf"]
    employer_total = totals["employer_total"]
    scale = policy.scale
    not_required = financial_status == "notRequired"
    wages_exists = (not not_required) and gross_total > 0
    employer_exists = (not not_required) and employer_total > 0

    slot_enabled = {
        SLOT_WAGES: wages_exists,
        SLOT_EMPLOYER: employer_exists,
    }
    detail_out = []
    for detail in computation.details:
        slot = detail.slot()
        detail_out.append(
            mer.Detail(
                detail.detail_id,
                detail.raw_amount,
                detail.amount,
                detail.rounding_delta,
                slot if slot is not None and slot_enabled[slot] else None,
            )
        )

    candidates = []
    try:
        if wages_exists:
            debit_lines = [
                (code, format_amount(amount, scale))
                for code, amount in sorted(expense_gross.items())
                if amount > 0
            ]
            credit_lines = [
                (
                    mapping.wage_payable_code,
                    format_amount(gross_total, scale),
                )
            ]
            candidates.append(
                _voucher(
                    binding,
                    company,
                    policy,
                    chart,
                    period,
                    source,
                    business,
                    execution_id,
                    voucher_date,
                    SLOT_WAGES,
                    "工资计提",
                    debit_lines,
                    credit_lines,
                )
            )
        if employer_exists:
            debit_lines = [
                (code, format_amount(amount, scale))
                for code, amount in sorted(expense_employer.items())
                if amount > 0
            ]
            credit_lines = []
            if employer_si_total > 0:
                credit_lines.append(
                    (
                        mapping.social_insurance_payable_code,
                        format_amount(employer_si_total, scale),
                    )
                )
            if employer_hf_total > 0:
                credit_lines.append(
                    (
                        mapping.housing_fund_payable_code,
                        format_amount(employer_hf_total, scale),
                    )
                )
            candidates.append(
                _voucher(
                    binding,
                    company,
                    policy,
                    chart,
                    period,
                    source,
                    business,
                    execution_id,
                    voucher_date,
                    SLOT_EMPLOYER,
                    "单位承担社保公积金计提",
                    debit_lines,
                    credit_lines,
                )
            )
    except EfsError as error:
        return _Computation(
            issues=(
                mer.Issue(
                    error.code,
                    "blocking",
                    mer._issue_path(error.path),
                    error.message,
                ),
            )
        )

    warning = None
    if not wages_exists and not employer_exists and not not_required:
        warning = mer.Issue(
            E_ZERO_ACCRUAL,
            "warning",
            "/source/allocations",
            "the confirmed summary produces no accrual amount at the policy scale",
        )
    return _Computation(
        details=detail_out,
        candidates=candidates,
        issues=(),
        warning=warning,
    )


def _voucher(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    business,
    execution_id,
    voucher_date,
    slot,
    summary,
    debit_lines,
    credit_lines,
):
    entries = tuple(
        Entry(code, "debit", amount) for code, amount in debit_lines
    ) + tuple(
        Entry(code, "credit", amount) for code, amount in credit_lines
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
        slot,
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
    return voucher


def _build(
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
    return mer._build_result(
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
        tuple(details),
        tuple(candidates),
        tuple(issues),
    )


def evaluate_payroll(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    confirmation,
    review,
    review_evidence,
    history,
    execution_id,
    started_at,
    module=MODULE,
    module_version=MODULE_VERSION,
    voucher_date=None,
):
    """Evaluate one explicit payroll attempt and return a MonthEndResult."""
    if module != MODULE:
        fail(
            E.E_CONTEXT_MISMATCH,
            "/executionRecord/module",
            "the payroll engine evaluates only the payroll-accrual module",
        )
    if confirmation is not None and not isinstance(
        confirmation, PayrollConfirmation
    ):
        confirmation = PayrollConfirmation.from_mapping(confirmation)
    require_uuid4(execution_id, "/executionId")
    ids.parse_timestamp(started_at, "/startedAt")
    if history is None:
        fail(E.E_INPUT_REQUIRED, "/history", "history must be supplied explicitly")
    if review is None:
        fail(E.E_INPUT_REQUIRED, "/review", "review must be supplied explicitly")
    check_contexts(binding, company, policy, chart, period, source)
    materials = mer._result_evidence_materials(
        company, policy, chart, period, source, review, None, None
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
    current_input = input_sha256(
        business, company.currency, module_version, evidence
    )
    if voucher_date is None:
        voucher_date = period.end_date.isoformat()
    ids.parse_date(voucher_date, "/voucher/date")

    try:
        plan = mer._analyze(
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
        return _build(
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
            (
                mer.Issue(
                    error.code,
                    "blocking",
                    mer._issue_path(error.path),
                    error.message,
                ),
            ),
        )

    confirmation_issues = _confirmation_issues(
        binding, source, confirmation, business, review, started_at
    )

    if plan.decision in ("conflict", "rejected"):
        code = "CONFLICT" if plan.decision == "conflict" else "REJECTED"
        return _build(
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
            (
                mer.Issue(
                    code,
                    "blocking",
                    "/review",
                    "the attempt cannot produce candidates",
                ),
            ),
        )

    if confirmation_issues:
        return _build(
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
            confirmation_issues,
        )

    if plan.decision == "duplicate":
        original = plan.last.result
        if original.execution_record.status == "warning":
            issues = (
                mer.Issue(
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
        return _build(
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

    if period.status != "open":
        return _build(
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
            (
                mer.Issue(
                    E_PERIOD_CLOSED,
                    "blocking",
                    "/period/status",
                    "the accounting period is closed",
                ),
            ),
        )

    computation = _compute(
        binding,
        company,
        policy,
        chart,
        period,
        source,
        business,
        execution_id,
        voucher_date,
        review.financial_status,
    )
    if computation.issues:
        return _build(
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
            computation.issues,
        )
    issues = (computation.warning,) if computation.warning is not None else ()
    status = "warning" if issues else "success"
    return _build(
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
        computation.details,
        computation.candidates,
        issues,
    )


def verify_payroll_result(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    confirmation,
    review,
    review_evidence,
    history,
    result,
):
    """Re-evaluate a recorded result and compare it byte-for-value.

    The check is deterministic: it uses the recorded execution id and startedAt,
    so an accepted result must be exactly reproducible from the same explicit
    materials.  It returns a small summary mapping and raises ``EfsError`` on
    any mismatch.
    """
    record = result.execution_record
    if record.module != MODULE:
        fail(
            E.E_CONTEXT_MISMATCH,
            "/executionRecord/module",
            "the result was not produced by the payroll module",
        )
    if record.module_version != MODULE_VERSION:
        fail(
            E.E_VERSION_UNSUPPORTED,
            "/executionRecord/moduleVersion",
            "the result was produced by another module version",
        )
    expected = evaluate_payroll(
        binding,
        company,
        policy,
        chart,
        period,
        source,
        confirmation,
        review,
        review_evidence,
        history,
        execution_id=record.execution_id,
        started_at=record.started_at,
        module=record.module,
        module_version=record.module_version,
    )
    if expected.to_dict() != result.to_dict():
        fail(
            E.E_RESULT_INCONSISTENT,
            "/monthEndResult",
            "the recorded result does not match a fresh deterministic evaluation",
        )
    business = business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        record.module,
        source.source_system,
        source.source_id,
    )
    mer.validate_result_against_context(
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
    materials = mer._result_evidence_materials(
        company, policy, chart, period, source, review, None, None
    )
    evidence = build_evidence(materials)
    if [dict(entry) for entry in record.evidence] != evidence:
        fail(
            E.E_EVIDENCE_MISMATCH,
            "/executionRecord/evidence",
            "evidence does not match the supplied materials",
        )
    if (
        input_sha256(business, company.currency, record.module_version, evidence)
        != record.input_sha256
    ):
        fail(
            E.E_DIGEST_MISMATCH,
            "/executionRecord/inputSha256",
            "inputSha256 does not match",
        )
    expected_output = output_sha256(
        [detail.to_dict() for detail in result.details],
        [voucher.to_dict() for voucher in result.candidate_vouchers],
        [issue.to_dict() for issue in result.issues],
    )
    if expected_output != record.output_sha256:
        fail(
            E.E_DIGEST_MISMATCH,
            "/executionRecord/outputSha256",
            "outputSha256 does not match",
        )
    return {
        "businessId": business,
        "executionId": record.execution_id,
        "status": record.status,
        "decision": record.decision,
        "details": len(result.details),
        "candidates": len(result.candidate_vouchers),
        "issues": len(result.issues),
        "moduleVersion": record.module_version,
    }


def new_execution_id():
    return str(uuid.uuid4())

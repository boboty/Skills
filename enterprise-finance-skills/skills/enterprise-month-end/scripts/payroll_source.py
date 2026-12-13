"""EFS-04 payroll accrual source and external-confirmation materials.

This module is specific to the payroll accrual business module.  It defines a
versioned source object (``efs/payroll-accrual-source/v1``) plus a separate
external-confirmation object.  The source has no public Schema: it is a module
input and its full ``to_dict()`` projection participates in the EFS-01 source
evidence digest, so any change to the confirmed summary, the account mapping or
the revision changes the input fingerprint.

Only fictional aggregate amounts are accepted.  There is no employee-level
field, no individual income tax, no social-insurance rate or base calculation
and no payment instruction.  The module never reads an employee record or a
production system; every value is supplied explicitly by the caller.

Money is kept as the original lexical string and parsed with the EFS-01 exact
Decimal helpers.  The source is a *set* keyed by ``(departmentId,
expenseNature)``: the parser sorts the rows into that order and rejects a
duplicate key, so a re-ordered file is the same confirmed content.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from efs_core import errors as E  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.amounts import parse_amount_text  # noqa: E402
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.errors import fail  # noqa: E402
from efs_core.fields import (  # noqa: E402
    check_fields,
    require_array,
    require_int,
    require_object,
    require_text,
)

VERSION_SOURCE = "efs/payroll-accrual-source/v1"
VERSION_CONFIRMATION = "efs/payroll-confirmation/v1"
CONFIRMATION_KIND = "payroll-confirmation"

# Component order used by the detail ids and by the deterministic construction.
COMPONENTS = (
    "gross",
    "employer-si",
    "employer-hf",
    "personal-si",
    "personal-hf",
)

# Stable candidate-voucher slots (also the detail slot values).  The
# personal-borne portion is presentation-only: it has no slot and never
# becomes a candidate, so only the two authorised accrual slots exist.
SLOT_WAGES = "wages"
SLOT_EMPLOYER = "employer"


class PayrollRef:
    """An explicit reference to an entry in the payroll evidence table."""

    __slots__ = ("id", "sha256")

    def __init__(self, id, sha256):
        self.id = id
        self.sha256 = sha256

    def to_dict(self):
        return {"id": self.id, "sha256": self.sha256}


def parse_ref(obj, path):
    require_object(obj, path)
    check_fields(obj, ("id", "sha256"), path)
    return PayrollRef(
        ids.require_id(obj["id"], path + "/id"),
        ids.require_hash(obj["sha256"], path + "/sha256"),
    )


class AccountMapping:
    """Versioned, chart-bound account mapping for the payroll module.

    The mapping is an explicit external configuration, not a classification
    inferred from account codes.  ``chartId`` and ``chartRevision`` bind it to
    exactly one chart snapshot.  Only the three accounts needed by the two
    authorised accrual candidates are required.  The former personal
    settlement accounts are accepted as optional legacy fields but are unused:
    the personal-borne portion is presented in the details only.
    """

    __slots__ = (
        "revision",
        "chart_id",
        "chart_revision",
        "wage_payable_code",
        "social_insurance_payable_code",
        "housing_fund_payable_code",
        "personal_social_insurance_payable_code",
        "personal_housing_fund_payable_code",
    )

    FIELDS = (
        "revision",
        "chartId",
        "chartRevision",
        "wagePayableCode",
        "socialInsurancePayableCode",
        "housingFundPayableCode",
    )

    LEGACY_FIELDS = (
        "personalSocialInsurancePayableCode",
        "personalHousingFundPayableCode",
    )

    def __init__(
        self,
        revision,
        chart_id,
        chart_revision,
        wage_payable_code,
        social_insurance_payable_code,
        housing_fund_payable_code,
        personal_social_insurance_payable_code=None,
        personal_housing_fund_payable_code=None,
    ):
        self.revision = revision
        self.chart_id = chart_id
        self.chart_revision = chart_revision
        self.wage_payable_code = wage_payable_code
        self.social_insurance_payable_code = social_insurance_payable_code
        self.housing_fund_payable_code = housing_fund_payable_code
        self.personal_social_insurance_payable_code = (
            personal_social_insurance_payable_code
        )
        self.personal_housing_fund_payable_code = (
            personal_housing_fund_payable_code
        )

    @classmethod
    def from_mapping(cls, obj, path="/source/accountMapping"):
        require_object(obj, path)
        check_fields(
            obj,
            cls.FIELDS,
            path,
            allowed=cls.FIELDS + cls.LEGACY_FIELDS,
        )
        legacy_personal_si = obj.get("personalSocialInsurancePayableCode")
        if legacy_personal_si is not None:
            legacy_personal_si = ids.require_id(
                legacy_personal_si,
                path + "/personalSocialInsurancePayableCode",
            )
        legacy_personal_hf = obj.get("personalHousingFundPayableCode")
        if legacy_personal_hf is not None:
            legacy_personal_hf = ids.require_id(
                legacy_personal_hf,
                path + "/personalHousingFundPayableCode",
            )
        return cls(
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            chart_id=ids.require_id(obj["chartId"], path + "/chartId"),
            chart_revision=require_int(
                obj["chartRevision"], path + "/chartRevision", minimum=1
            ),
            wage_payable_code=ids.require_id(
                obj["wagePayableCode"], path + "/wagePayableCode"
            ),
            social_insurance_payable_code=ids.require_id(
                obj["socialInsurancePayableCode"],
                path + "/socialInsurancePayableCode",
            ),
            housing_fund_payable_code=ids.require_id(
                obj["housingFundPayableCode"], path + "/housingFundPayableCode"
            ),
            personal_social_insurance_payable_code=legacy_personal_si,
            personal_housing_fund_payable_code=legacy_personal_hf,
        )

    def to_dict(self):
        data = {
            "revision": self.revision,
            "chartId": self.chart_id,
            "chartRevision": self.chart_revision,
            "wagePayableCode": self.wage_payable_code,
            "socialInsurancePayableCode": self.social_insurance_payable_code,
            "housingFundPayableCode": self.housing_fund_payable_code,
        }
        if self.personal_social_insurance_payable_code is not None:
            data["personalSocialInsurancePayableCode"] = (
                self.personal_social_insurance_payable_code
            )
        if self.personal_housing_fund_payable_code is not None:
            data["personalHousingFundPayableCode"] = (
                self.personal_housing_fund_payable_code
            )
        return data

    def payable_pairs(self):
        """(field name, account code) pairs for the accrual payable accounts."""
        return (
            ("wagePayableCode", self.wage_payable_code),
            ("socialInsurancePayableCode", self.social_insurance_payable_code),
            ("housingFundPayableCode", self.housing_fund_payable_code),
        )


class Allocation:
    """One confirmed aggregate by department, expense nature and account."""

    __slots__ = (
        "department_id",
        "department_name",
        "expense_nature",
        "expense_account_code",
        "gross_wages",
        "employer_social_insurance",
        "employer_housing_fund",
        "personal_social_insurance",
        "personal_housing_fund",
    )

    FIELDS = (
        "departmentId",
        "departmentName",
        "expenseNature",
        "expenseAccountCode",
        "grossWages",
        "employerSocialInsurance",
        "employerHousingFund",
        "personalSocialInsurance",
        "personalHousingFund",
    )

    def __init__(
        self,
        department_id,
        department_name,
        expense_nature,
        expense_account_code,
        gross_wages,
        employer_social_insurance,
        employer_housing_fund,
        personal_social_insurance,
        personal_housing_fund,
    ):
        self.department_id = department_id
        self.department_name = department_name
        self.expense_nature = expense_nature
        self.expense_account_code = expense_account_code
        self.gross_wages = gross_wages
        self.employer_social_insurance = employer_social_insurance
        self.employer_housing_fund = employer_housing_fund
        self.personal_social_insurance = personal_social_insurance
        self.personal_housing_fund = personal_housing_fund

    @classmethod
    def from_mapping(cls, obj, path):
        require_object(obj, path)
        check_fields(obj, cls.FIELDS, path)
        values = {}
        for name in (
            "grossWages",
            "employerSocialInsurance",
            "employerHousingFund",
            "personalSocialInsurance",
            "personalHousingFund",
        ):
            value = obj[name]
            parse_amount_text(value, path + "/" + name)
            values[name] = value
        return cls(
            department_id=ids.require_id(obj["departmentId"], path + "/departmentId"),
            department_name=require_text(
                obj["departmentName"], path + "/departmentName"
            ),
            expense_nature=ids.require_id(
                obj["expenseNature"], path + "/expenseNature"
            ),
            expense_account_code=ids.require_id(
                obj["expenseAccountCode"], path + "/expenseAccountCode"
            ),
            gross_wages=values["grossWages"],
            employer_social_insurance=values["employerSocialInsurance"],
            employer_housing_fund=values["employerHousingFund"],
            personal_social_insurance=values["personalSocialInsurance"],
            personal_housing_fund=values["personalHousingFund"],
        )

    def to_dict(self):
        return {
            "departmentId": self.department_id,
            "departmentName": self.department_name,
            "expenseNature": self.expense_nature,
            "expenseAccountCode": self.expense_account_code,
            "grossWages": self.gross_wages,
            "employerSocialInsurance": self.employer_social_insurance,
            "employerHousingFund": self.employer_housing_fund,
            "personalSocialInsurance": self.personal_social_insurance,
            "personalHousingFund": self.personal_housing_fund,
        }

    def amounts(self):
        """(component, lexical amount) pairs in the fixed component order."""
        return (
            ("gross", self.gross_wages),
            ("employer-si", self.employer_social_insurance),
            ("employer-hf", self.employer_housing_fund),
            ("personal-si", self.personal_social_insurance),
            ("personal-hf", self.personal_housing_fund),
        )


class PayrollSource:
    """The versioned payroll-accrual source object.

    It exposes ``company_id``/``ledger_id``/``period_id``/``source_system``/
    ``source_id`` so the EFS-01 context checks and business-id derivation apply
    unchanged, while ``to_dict()`` carries the full module content.
    """

    __slots__ = (
        "company_id",
        "ledger_id",
        "period_id",
        "source_system",
        "source_id",
        "source_revision",
        "confirmation_ref",
        "account_mapping",
        "allocations",
    )

    FIELDS = (
        "schemaVersion",
        "companyId",
        "ledgerId",
        "periodId",
        "sourceSystem",
        "sourceId",
        "sourceRevision",
        "confirmationRef",
        "accountMapping",
        "allocations",
    )

    def __init__(
        self,
        company_id,
        ledger_id,
        period_id,
        source_system,
        source_id,
        source_revision,
        confirmation_ref,
        account_mapping,
        allocations,
    ):
        self.company_id = company_id
        self.ledger_id = ledger_id
        self.period_id = period_id
        self.source_system = source_system
        self.source_id = source_id
        self.source_revision = source_revision
        self.confirmation_ref = confirmation_ref
        self.account_mapping = account_mapping
        self.allocations = tuple(allocations)

    @classmethod
    def from_mapping(cls, obj, path="/source"):
        require_object(obj, path)
        check_fields(obj, cls.FIELDS, path)
        if obj["schemaVersion"] != VERSION_SOURCE:
            fail(
                E.E_VERSION_UNSUPPORTED,
                path + "/schemaVersion",
                "unsupported payroll source schemaVersion",
            )
        raw_allocations = require_array(obj["allocations"], path + "/allocations")
        allocations = []
        seen = set()
        for index, raw in enumerate(raw_allocations):
            item_path = "%s/allocations/%d" % (path, index)
            allocation = Allocation.from_mapping(raw, item_path)
            key = (allocation.department_id, allocation.expense_nature)
            if key in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/departmentId",
                    "duplicate department and expense nature allocation",
                )
            seen.add(key)
            allocations.append(allocation)
        if not allocations:
            fail(
                E.E_STRUCT_ORDER,
                path + "/allocations",
                "allocations must not be empty",
            )
        allocations.sort(key=lambda item: (item.department_id, item.expense_nature))
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            source_system=ids.require_id(
                obj["sourceSystem"], path + "/sourceSystem"
            ),
            source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
            source_revision=require_int(
                obj["sourceRevision"], path + "/sourceRevision", minimum=1
            ),
            confirmation_ref=parse_ref(
                obj["confirmationRef"], path + "/confirmationRef"
            ),
            account_mapping=AccountMapping.from_mapping(
                obj["accountMapping"], path + "/accountMapping"
            ),
            allocations=allocations,
        )

    def to_dict(self):
        return {
            "schemaVersion": VERSION_SOURCE,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "sourceRevision": self.source_revision,
            "confirmationRef": self.confirmation_ref.to_dict(),
            "accountMapping": self.account_mapping.to_dict(),
            "allocations": [allocation.to_dict() for allocation in self.allocations],
        }

    def content_sha256(self):
        """Digest of the confirmed calculation content.

        It covers the revision, the account mapping and the sorted allocation
        rows.  The external confirmation object must repeat this digest, so an
        unconfirmed or silently altered summary is not accepted.
        """
        return sha256_hex(
            {
                "sourceRevision": self.source_revision,
                "accountMapping": self.account_mapping.to_dict(),
                "allocations": [
                    allocation.to_dict() for allocation in self.allocations
                ],
            }
        )


class PayrollConfirmation:
    """The external confirmation of one payroll source revision."""

    __slots__ = (
        "company_id",
        "ledger_id",
        "business_id",
        "period_id",
        "source_system",
        "source_id",
        "source_revision",
        "source_content_sha256",
        "confirmed_at",
        "confirmed_by",
    )

    FIELDS = (
        "kind",
        "companyId",
        "ledgerId",
        "businessId",
        "periodId",
        "sourceSystem",
        "sourceId",
        "sourceRevision",
        "sourceContentSha256",
        "confirmedAt",
        "confirmedBy",
    )

    def __init__(
        self,
        company_id,
        ledger_id,
        business_id,
        period_id,
        source_system,
        source_id,
        source_revision,
        source_content_sha256,
        confirmed_at,
        confirmed_by,
    ):
        self.company_id = company_id
        self.ledger_id = ledger_id
        self.business_id = business_id
        self.period_id = period_id
        self.source_system = source_system
        self.source_id = source_id
        self.source_revision = source_revision
        self.source_content_sha256 = source_content_sha256
        self.confirmed_at = confirmed_at
        self.confirmed_by = confirmed_by

    @classmethod
    def from_mapping(cls, obj, path="/payrollEvidence"):
        require_object(obj, path)
        check_fields(obj, cls.FIELDS, path)
        if obj["kind"] != CONFIRMATION_KIND:
            fail(
                E.E_EVIDENCE_KIND,
                path + "/kind",
                "expected a payroll confirmation",
            )
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            business_id=ids.require_hash(
                obj["businessId"], path + "/businessId"
            ),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            source_system=ids.require_id(
                obj["sourceSystem"], path + "/sourceSystem"
            ),
            source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
            source_revision=require_int(
                obj["sourceRevision"], path + "/sourceRevision", minimum=1
            ),
            source_content_sha256=ids.require_hash(
                obj["sourceContentSha256"], path + "/sourceContentSha256"
            ),
            confirmed_at=ids.parse_timestamp(
                obj["confirmedAt"], path + "/confirmedAt"
            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            confirmed_by=require_text(obj["confirmedBy"], path + "/confirmedBy"),
        )

    def to_dict(self):
        return {
            "kind": CONFIRMATION_KIND,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "businessId": self.business_id,
            "periodId": self.period_id,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "sourceRevision": self.source_revision,
            "sourceContentSha256": self.source_content_sha256,
            "confirmedAt": self.confirmed_at,
            "confirmedBy": self.confirmed_by,
        }


def parse_payroll_evidence(obj, path="/payrollEvidence"):
    """Parse the module-specific confirmation table (``id -> object``)."""
    require_object(obj, path)
    table = {}
    for key in obj:
        item_path = "%s/%s" % (path, key)
        ids.require_id(key, item_path)
        entry = require_object(obj[key], item_path)
        kind = entry.get("kind")
        if kind != CONFIRMATION_KIND:
            fail(
                E.E_EVIDENCE_KIND,
                item_path + "/kind",
                "unsupported payroll evidence kind",
            )
        table[key] = PayrollConfirmation.from_mapping(entry, item_path)
    return table

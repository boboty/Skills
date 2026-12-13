"""Payroll-specific parsing of explicit EFS-01 history materials.

EFS-01's ``parse_history`` always parses ``materials.source`` as the fixed
``SourceDocument`` fixture input.  The payroll module has its own versioned
source object, so it parses the same history envelope with *its own* source
parser.  Everything else follows the EFS-01 history contract unchanged; the
result objects are the ordinary ``HistoryItem`` values consumed by
``month_end_result._analyze``.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import month_end_result as mer  # noqa: E402
from efs_core import errors as E  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
)
from efs_core.errors import fail  # noqa: E402
from efs_core.fields import check_fields, require_object  # noqa: E402
from payroll_source import PayrollSource  # noqa: E402

MATERIAL_ROLES = (
    "chart",
    "company",
    "period",
    "policy",
    "review",
    "source",
    "reviewEvidence",
)


def parse_payroll_history(obj, path="/history"):
    """Parse an explicit history array whose sources are payroll sources."""
    if type(obj) is not list:
        fail(E.E_STRUCT_TYPE, path, "history must be an explicit array")
    items = []
    for index, raw in enumerate(obj):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("result", "materials"), item_path)
        materials_raw = require_object(raw["materials"], item_path + "/materials")
        allowed = MATERIAL_ROLES + ("opening", "previous")
        check_fields(
            materials_raw,
            MATERIAL_ROLES,
            item_path + "/materials",
            allowed=allowed,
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
            "review": mer.parse_review(
                materials_raw["review"], item_path + "/materials/review"
            ),
            "source": PayrollSource.from_mapping(
                materials_raw["source"], item_path + "/materials/source"
            ),
            "reviewEvidence": mer.parse_review_evidence(
                materials_raw["reviewEvidence"],
                item_path + "/materials/reviewEvidence",
            ),
        }
        for role in ("opening", "previous"):
            if role in materials_raw:
                mer._parse_snapshot_identity(
                    materials_raw[role], item_path + "/materials/" + role
                )
                materials[role] = materials_raw[role]
        result = mer.parse_month_end_result(
            raw["result"], item_path + "/result"
        )
        items.append(
            mer.HistoryItem(
                raw=raw,
                result=result,
                materials=materials,
                review=materials["review"],
                review_evidence=materials["reviewEvidence"],
            )
        )
    return tuple(items)

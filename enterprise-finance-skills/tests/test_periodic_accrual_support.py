"""Fictional EFS-05 periodic-accrual materials shared by the standard-library tests.

Everything here is invented. The helpers build a self-consistent material set,
seed one explicit confirmed opening baseline and run a single month through the
shared month-end assembly. Nothing reads a real ledger or a user directory, and
nothing imports the depreciation (EFS-02) professional calculation.
"""

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import month_end_result as mer  # noqa: E402
import month_end_snapshot as snap  # noqa: E402
import periodic_accrual_engine as engine  # noqa: E402

from efs_core import ids  # noqa: E402
from efs_core.canonical import canonical_bytes, sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core.identity import business_id  # noqa: E402

EXEC_2026_01 = "11111111-1111-4111-8111-111111111111"
EXEC_2026_02 = "22222222-2222-4222-9222-222222222222"
EXEC_2026_03 = "33333333-3333-4333-a333-333333333333"
EXEC_2026_12 = "44444444-4444-4444-8444-444444444444"
EXEC_2027_01 = "55555555-5555-4555-8555-555555555555"
EXEC_RERUN = "66666666-6666-4666-8666-666666666666"
EXEC_2026_11 = "77777777-7777-4777-8777-777777777777"
EXEC_2027_02 = "88888888-8888-4888-8888-888888888888"
EXEC_2026_10 = "99999999-9999-4999-8999-999999999999"

COMPANY_ID = "demo-acme"
LEDGER_ID = "ledger-001"
CURRENCY = "CNY"
ITEM_ID = "expense-item-001"
MODULE = engine.MODULE

# Chart accounts must be sorted ascending by code.
ACCOUNTS = (
    {"code": "1002", "name": "虚构银行存款", "enabled": True, "postable": True},
    {"code": "2241", "name": "虚构其他应付款", "enabled": True, "postable": True},
    {"code": "6601", "name": "虚构销售费用", "enabled": True, "postable": True},
    {"code": "6602", "name": "虚构管理费用", "enabled": True, "postable": True},
)


def item_obj(**changes):
    data = {
        "schemaVersion": engine.VERSION_ITEM,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "itemId": ITEM_ID,
        "revision": 1,
        "expenseScope": "虚构办公场地月度租金",
        "nature": "ACCRUAL",
        "startPeriod": "2026-01",
        "endPeriod": "2026-12",
        "frequency": "MONTHLY",
        "amountPerOccurrence": "1200.00",
        "expenseAccountCode": "6602",
        "accrualAccountCode": "2241",
        "reversalPolicy": "NONE",
        "policyId": "periodic-explicit",
        "policyRevision": 1,
    }
    data.update(changes)
    return data


def policy_obj(**changes):
    data = {
        "schemaVersion": engine.VERSION_POLICY,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "policyId": "periodic-explicit",
        "revision": 1,
        "supportedFrequencies": ["MONTHLY", "QUARTERLY", "SEMIANNUAL", "ANNUAL"],
        "supportedNatures": ["ACCRUAL"],
        "supportedReversalPolicies": ["NONE", "MANUAL_ONLY"],
    }
    data.update(changes)
    return data


def contexts(period_id):
    first, last = ids.month_bounds(period_id)
    return {
        "workspace-binding.json": {
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "currency": CURRENCY,
        },
        "company.json": {
            "schemaVersion": "efs/company/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "name": "虚构环城样例企业",
            "currency": CURRENCY,
        },
        "accounting-policy.json": {
            "schemaVersion": "efs/accounting-policy/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "policyId": "local",
            "revision": 1,
            "validFrom": "2020-01-01",
            "validTo": "2035-12-31",
            "scale": 2,
            "rounding": "HALF_UP",
        },
        "chart-of-accounts.json": {
            "schemaVersion": "efs/chart-of-accounts/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "chartId": "main",
            "revision": 1,
            "periodId": period_id,
            "accounts": [dict(item) for item in ACCOUNTS],
        },
        "accounting-period.json": {
            "schemaVersion": "efs/accounting-period/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "periodId": period_id,
            "startDate": first.isoformat(),
            "endDate": last.isoformat(),
            "status": "open",
        },
    }


def _accounting_policy():
    return AccountingPolicy.from_mapping(contexts("2026-01")["accounting-policy.json"])


def business_for(period_id):
    return business_id(
        COMPANY_ID, LEDGER_ID, period_id, MODULE, engine.SOURCE_SYSTEM, ITEM_ID
    )


def opening_content(item_raw, opening_period):
    item = engine.PeriodicItem.from_mapping(item_raw)
    return engine.opening_content(item, _accounting_policy(), opening_period)


def opening_objects(item_raw, opening_period):
    content = opening_content(item_raw, opening_period)
    confirmation = {
        "schemaVersion": snap.CONFIRMATION_VERSION,
        "id": "opening-" + opening_period,
        "kind": snap.CONFIRM_OPENING,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "objectId": item_raw["itemId"],
        "periodId": opening_period,
        "contentSha256": sha256_hex(content),
        "confirmedAt": "2025-12-31T23:59:59Z",
    }
    snapshot = engine.build_opening_snapshot(
        {
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "currency": CURRENCY,
            "module": MODULE,
            "objectId": item_raw["itemId"],
        },
        opening_period,
        content,
    )
    return snapshot, confirmation


def _review(period_id, status="unposted", extra=None):
    business = business_for(period_id)
    last = ids.month_bounds(period_id)[1]
    as_of = last.isoformat() + "T10:00:00Z"
    valid_until = last.isoformat() + "T10:00:01Z"
    basis_id = "basis-" + period_id
    basis = {
        "kind": "basis",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "historyComplete": True,
        "historyExecutions": [],
        "financialStatus": status,
    }
    if status == "unposted":
        basis["inTransit"] = False
    elif status == "notRequired":
        basis["reason"] = "虚构复核确认本期无需计提"
    review = {
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "basisRef": {"id": basis_id, "sha256": sha256_hex(basis)},
        "historyComplete": True,
        "historyExecutions": [],
        "financialStatus": status,
        "withdrawals": [],
    }
    if extra:
        review.update(extra)
    return review, {basis_id: basis}


def build_materials(
    period_id="2026-01",
    item=None,
    policy=None,
    opening_period=None,
    status="unposted",
):
    item_raw = item if item is not None else item_obj()
    policy_raw = policy if policy is not None else policy_obj()
    if opening_period is None:
        opening_period = snap.previous_period(period_id)
    materials = contexts(period_id)
    materials["periodic-accrual-item.json"] = item_raw
    materials["periodic-accrual-policy.json"] = policy_raw
    review, evidence = _review(period_id, status)
    materials["review.json"] = review
    materials["review-evidence.json"] = evidence
    materials["history.json"] = []
    opening_snapshot, opening_confirmation = opening_objects(item_raw, opening_period)
    materials["opening-snapshot.json"] = opening_snapshot
    materials["opening-confirmation.json"] = opening_confirmation
    return materials


def write_materials(directory, materials):
    os.makedirs(directory, exist_ok=True)
    for name, value in materials.items():
        _write_json(os.path.join(directory, name), value)


def _write_json(path, obj):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(obj))
        handle.write(b"\n")


def make_store(store_dir, item_raw=None):
    item_raw = item_raw if item_raw is not None else item_obj()
    return snap.SnapshotStore(
        store_dir,
        COMPANY_ID,
        LEDGER_ID,
        CURRENCY,
        MODULE,
        item_raw["itemId"],
    )


def seed_opening(store_dir, materials, opening_period=None):
    item_raw = materials["periodic-accrual-item.json"]
    if opening_period is None:
        opening_period = materials["opening-snapshot.json"]["periodId"]
    snapshot, confirmation = opening_objects(item_raw, opening_period)
    store = make_store(store_dir, item_raw)
    store.seed_opening(snapshot, confirmation)
    return store


def run_month(materials_dir, store_dir, out_dir, execution_id, started_at):
    import periodic_accrual as entry

    assembled, store, item, policy, identity = entry._prepare(
        materials_dir, store_dir, None, None, execution_id, started_at
    )
    entry._write_outputs(out_dir, assembled)
    return assembled, store, item, policy, identity


def start_of(period_id):
    return ids.month_bounds(period_id)[1].isoformat() + "T10:00:00Z"


def posting_object(
    result,
    currency=CURRENCY,
    period_id=None,
    posted_at=None,
    voucher_numbers=("FI-0001",),
):
    record = result.execution_record
    entries = []
    for voucher in result.candidate_vouchers:
        for entry in voucher.entries:
            entries.append(
                {
                    "slot": voucher.slot,
                    "accountCode": entry.account_code,
                    "side": entry.side,
                    "amount": entry.amount,
                }
            )
    return {
        "kind": "posting",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": record.business_id,
        "executionId": record.execution_id,
        "postedAt": posted_at or record.finished_at,
        "periodId": period_id or record.period_id,
        "currency": currency,
        "voucherNumbers": list(voucher_numbers),
        "entries": entries,
    }


def make_confirmation(assembled, snapshot, financial_status="posted", posting_ref=None):
    if financial_status == "posted" and posting_ref is None:
        raise ValueError("a posted confirmation requires an explicit posting reference")
    confirmation = {
        "schemaVersion": snap.CONFIRMATION_VERSION,
        "id": "confirm-" + snapshot["periodId"],
        "kind": snap.CONFIRM_CLOSE,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "objectId": snapshot["objectId"],
        "periodId": snapshot["periodId"],
        "contentSha256": sha256_hex(snapshot["content"]),
        "resultSha256": sha256_hex(assembled.result.to_dict()),
        "financialStatus": financial_status,
        "confirmedAt": snapshot["periodId"] + "-28T12:00:00Z",
        "unresolvedMatters": [],
    }
    if financial_status == "posted":
        confirmation["postingRef"] = posting_ref
    else:
        confirmation["reason"] = "虚构复核确认本期无需计提"
    return confirmation


def posted_confirmation(assembled, snapshot, posted_at=None):
    posting = posting_object(
        assembled.result, period_id=snapshot["periodId"], posted_at=posted_at
    )
    reference = {"id": "posting-" + snapshot["periodId"], "sha256": sha256_hex(posting)}
    confirmation = make_confirmation(assembled, snapshot, "posted", posting_ref=reference)
    confirmation["posting"] = posting
    return confirmation, {reference["id"]: posting}


def not_required_confirmation(assembled, snapshot):
    return make_confirmation(assembled, snapshot, "notRequired")


def module_source(item_raw, policy_raw, period_id):
    item = engine.PeriodicItem.from_mapping(item_raw)
    policy = engine.PeriodicPolicy.from_mapping(policy_raw)
    return engine.PeriodicSource(item, policy, period_id).to_dict()


def history_item(result, materials, source_raw, prior_raw=None):
    item = {
        "result": result.to_dict(),
        "materials": {
            "chart": materials["chart-of-accounts.json"],
            "company": materials["company.json"],
            "period": materials["accounting-period.json"],
            "policy": materials["accounting-policy.json"],
            "review": materials["review.json"],
            "source": source_raw,
            "reviewEvidence": materials["review-evidence.json"],
        },
    }
    if prior_raw is not None:
        role = "opening" if prior_raw["kind"] == snap.KIND_OPENING else "previous"
        item["materials"][role] = prior_raw
    return item


def rerun_materials(materials, result, source_raw, prior_raw=None, status="unposted"):
    review = copy.deepcopy(materials["review.json"])
    evidence = copy.deepcopy(materials["review-evidence.json"])
    basis_id = review["basisRef"]["id"]
    basis = evidence[basis_id]
    declared = [
        {
            "executionId": result.execution_record.execution_id,
            "sha256": sha256_hex(result.to_dict()),
        }
    ]
    review["historyExecutions"] = declared
    review["currentExecutionId"] = result.execution_record.execution_id
    basis["historyExecutions"] = copy.deepcopy(declared)
    review["financialStatus"] = status
    basis["financialStatus"] = status
    if status == "unposted":
        basis["inTransit"] = False
        basis.pop("reason", None)
    elif status == "notRequired":
        basis["reason"] = "虚构复核确认本期无需计提"
        basis.pop("inTransit", None)
    review["basisRef"]["sha256"] = sha256_hex(basis)
    rerun = copy.deepcopy(materials)
    rerun["review.json"] = review
    rerun["review-evidence.json"] = {basis_id: basis}
    rerun["history.json"] = [history_item(result, materials, source_raw, prior_raw)]
    return rerun


def posted_review(materials, result, prior_raw=None):
    """Build a posted current review over an already recorded candidate result."""
    review = copy.deepcopy(materials["review.json"])
    evidence = copy.deepcopy(materials["review-evidence.json"])
    basis_id = review["basisRef"]["id"]
    basis = evidence[basis_id]
    posting = posting_object(result)
    reference = {"id": "posting-" + result.execution_record.period_id, "sha256": sha256_hex(posting)}
    declared = [
        {
            "executionId": result.execution_record.execution_id,
            "sha256": sha256_hex(result.to_dict()),
        }
    ]
    review["historyExecutions"] = declared
    review["currentExecutionId"] = result.execution_record.execution_id
    review["financialStatus"] = "posted"
    basis["historyExecutions"] = copy.deepcopy(declared)
    basis["financialStatus"] = "posted"
    basis.pop("inTransit", None)
    basis["postingRef"] = reference
    review["basisRef"]["sha256"] = sha256_hex(basis)
    out = copy.deepcopy(materials)
    out["review.json"] = review
    out["review-evidence.json"] = {basis_id: basis, reference["id"]: posting}
    out["history.json"] = [history_item(result, materials, module_source(
        materials["periodic-accrual-item.json"],
        materials["periodic-accrual-policy.json"],
        result.execution_record.period_id,
    ), prior_raw)]
    return out


def write_example(directory):
    """Generate the committed fictional example and its opening store."""
    materials = build_materials(
        "2026-03",
        opening_period="2026-02",
        status="unposted",
    )
    write_materials(directory, materials)
    store_dir = os.path.join(directory, "snapshot-store")
    store = seed_opening(store_dir, materials)
    opening = store.read_effective("2026-02")
    _write_json(os.path.join(directory, "opening-snapshot.json"), opening.raw)
    _write_json(
        os.path.join(directory, "opening-confirmation.json"),
        materials["opening-confirmation.json"],
    )
    import periodic_accrual as entry

    assembled, _store, _item, _policy, _identity = entry._prepare(
        directory, store_dir, None, None, EXEC_2026_03, start_of("2026-03")
    )
    entry._write_outputs(directory, assembled)
    return assembled

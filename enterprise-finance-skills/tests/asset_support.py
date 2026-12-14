"""Fictional EFS-02 fixed-asset materials shared by the standard-library tests.

Everything here is invented. The helpers build a self-consistent material set,
seed one explicit confirmed opening baseline and run a single month through the
shared assembly. Nothing reads a real ledger or a user directory.
"""

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import month_end_assembly as assembly  # noqa: E402
import month_end_result as mer  # noqa: E402
import month_end_snapshot as snap  # noqa: E402

import depreciation  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.amounts import parse_amount_text, quantize_amount  # noqa: E402
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core.identity import business_id  # noqa: E402

EXEC_2026_12 = "11111111-1111-4111-8111-111111111111"
EXEC_2027_01 = "22222222-2222-4222-9222-222222222222"
EXEC_2026_02 = "33333333-3333-4333-a333-333333333333"

COMPANY_ID = "demo-01"
LEDGER_ID = "ledger-001"
CURRENCY = "CNY"
ASSET_ID = "asset-001"
USAGE = "production"
MODULE = depreciation.MODULE

ACCOUNTS = (
    {"code": "001", "name": "虚构零一", "enabled": True, "postable": True},
    {"code": "002", "name": "虚构零二", "enabled": True, "postable": True},
    {"code": "1602", "name": "虚构累计折旧", "enabled": True, "postable": True},
    {"code": "5101", "name": "虚构制造费用", "enabled": True, "postable": True},
)


def ledger_obj(**changes):
    data = {
        "schemaVersion": depreciation.VERSION_LEDGER,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "assetId": ASSET_ID,
        "revision": 1,
        "assetName": "虚构数控机床",
        "usage": USAGE,
        "depreciationPolicyId": "straight-line-explicit",
        "depreciationPolicyRevision": 1,
        "originalCost": "120000.00",
        "residualValue": "6000.00",
        "usefulLifeMonths": 60,
        "inServiceDate": "2026-01-15",
    }
    data.update(changes)
    return data


def policy_obj(**changes):
    data = {
        "schemaVersion": depreciation.VERSION_POLICY,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "policyId": "straight-line-explicit",
        "revision": 1,
        "depreciationMethod": "STRAIGHT_LINE",
        "startRule": "MONTH_AFTER_IN_SERVICE",
        "endRule": "DISPOSAL_MONTH",
        "usageAccounts": [
            {
                "usage": USAGE,
                "expenseAccountCode": "5101",
                "accumulatedDepreciationCode": "1602",
            }
        ],
    }
    data.update(changes)
    return data


def _contexts(period_id):
    first, last = ids.month_bounds(period_id)
    return {
        "workspace-binding.json": {"companyId": COMPANY_ID, "ledgerId": LEDGER_ID, "currency": CURRENCY},
        "company.json": {
            "schemaVersion": "efs/company/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "name": "虚构星环样例企业",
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


def _company():
    return Company.from_mapping(_contexts("2026-12")["company.json"])


def _accounting_policy():
    return AccountingPolicy.from_mapping(_contexts("2026-12")["accounting-policy.json"])


def business_for(period_id, asset_id=ASSET_ID):
    return business_id(COMPANY_ID, LEDGER_ID, period_id, MODULE, depreciation.SOURCE_SYSTEM, asset_id)


def opening_content(ledger_raw, policy_raw, period_id):
    ledger = depreciation.AssetLedger.from_mapping(ledger_raw)
    dep_policy = depreciation.DepreciationPolicy.from_mapping(policy_raw)
    accounting = _accounting_policy()
    schedule = depreciation._schedule(ledger, dep_policy)
    months = ledger.useful_life_months
    start_index = snap.month_index(schedule["startMonth"])
    last_index = snap.month_index(schedule["lastDepreciationMonth"])
    opening_index = snap.month_index(period_id)
    eligible = last_index - start_index + 1
    if opening_index < start_index:
        done = 0
    else:
        done = max(0, min(opening_index - start_index + 1, eligible))
    base = ledger.original_cost - ledger.residual_value
    scale = accounting.scale
    monthly = quantize_amount(depreciation._divide(base, months), scale, accounting.rounding)
    if done == months:
        cumulative = base
    else:
        cumulative = depreciation._multiply(monthly, done)
    return {
        "assetId": ledger.asset_id,
        "originalCost": depreciation._plain(ledger.original_cost),
        "residualValue": depreciation._plain(ledger.residual_value),
        "depreciableBase": depreciation._plain(base),
        "usefulLifeMonths": months,
        "monthsDepreciated": done,
        "cumulativeDepreciation": mer.format_amount(cumulative, scale),
        "remainingMonths": months - done,
        "netBookValue": mer.format_amount(ledger.original_cost - cumulative, scale),
        "startMonth": schedule["startMonth"],
        "lastDepreciationMonth": schedule["lastDepreciationMonth"],
    }


def _review(period_id, status="unposted", extra=None, asset_id=ASSET_ID):
    business = business_for(period_id, asset_id)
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
        basis["reason"] = "fictional review found no postable amount"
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


def opening_objects(ledger_raw, policy_raw, period_id):
    content = opening_content(ledger_raw, policy_raw, period_id)
    closing = {
        "schemaVersion": snap.CONFIRMATION_VERSION,
        "id": "opening-" + period_id,
        "kind": snap.CONFIRM_OPENING,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "objectId": ledger_raw["assetId"],
        "periodId": period_id,
        "contentSha256": sha256_hex(content),
        "confirmedAt": "2026-11-30T23:59:59Z",
    }
    snapshot = {
        "schemaVersion": snap.SNAPSHOT_VERSION,
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "currency": CURRENCY,
        "module": MODULE,
        "objectId": ledger_raw["assetId"],
        "periodId": period_id,
        "version": 1,
        "kind": snap.KIND_OPENING,
        "status": snap.STATUS_CONFIRMED,
        "moduleVersion": depreciation.MODULE_VERSION,
        "executionId": None,
        "previousSha256": None,
        "supersedes": None,
        "content": content,
    }
    return snapshot, closing


def build_materials(period_id="2026-12", ledger=None, policy=None, opening_period=None, status="unposted"):
    ledger_raw = ledger if ledger is not None else ledger_obj()
    policy_raw = policy if policy is not None else policy_obj()
    if opening_period is None:
        opening_period = snap.previous_period(period_id)
    materials = _contexts(period_id)
    materials["asset-ledger.json"] = ledger_raw
    materials["depreciation-policy.json"] = policy_raw
    review, evidence = _review(period_id, status, asset_id=ledger_raw["assetId"])
    materials["review.json"] = review
    materials["review-evidence.json"] = evidence
    materials["history.json"] = []
    opening_snapshot, opening_confirmation = opening_objects(ledger_raw, policy_raw, opening_period)
    materials["opening-snapshot.json"] = opening_snapshot
    materials["opening-confirmation.json"] = opening_confirmation
    return materials


def write_materials(directory, materials):
    os.makedirs(directory, exist_ok=True)
    for name, value in materials.items():
        _write_json(os.path.join(directory, name), value)


def _write_json(path, obj):
    from efs_core.canonical import canonical_bytes

    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(obj))
        handle.write(b"\n")


def seed_opening(store_dir, materials, ledger_raw=None, policy_raw=None, opening_period=None):
    ledger_raw = ledger_raw if ledger_raw is not None else materials["asset-ledger.json"]
    policy_raw = policy_raw if policy_raw is not None else materials["depreciation-policy.json"]
    if opening_period is None:
        opening_period = materials["opening-snapshot.json"]["periodId"]
    snapshot, confirmation = opening_objects(ledger_raw, policy_raw, opening_period)
    store = make_store(store_dir, ledger_raw)
    store.seed_opening(snapshot, confirmation)
    return store


def make_store(store_dir, ledger_raw):
    return snap.SnapshotStore(
        store_dir,
        COMPANY_ID,
        LEDGER_ID,
        CURRENCY,
        MODULE,
        ledger_raw["assetId"],
    )


def run_month(materials_dir, store_dir, out_dir, execution_id, started_at):
    import enterprise_month_end as entry

    assembled, store, ledger, dep_policy, identity = entry._prepare(
        materials_dir, store_dir, None, None, execution_id, started_at
    )
    entry._write_outputs(out_dir, assembled)
    return assembled, store, ledger, dep_policy, identity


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
        "confirmedAt": snapshot["periodId"][:7] + "-28T12:00:00Z",
        "unresolvedMatters": [],
    }
    if financial_status == "posted":
        confirmation["postingRef"] = posting_ref
    else:
        confirmation["reason"] = "fictional review found no postable amount"
    return confirmation


def posted_confirmation(assembled, snapshot, posted_at=None):
    posting = posting_object(
        assembled.result,
        period_id=snapshot["periodId"],
        posted_at=posted_at,
    )
    reference = {
        "id": "posting-" + snapshot["periodId"],
        "sha256": sha256_hex(posting),
    }
    confirmation = make_confirmation(
        assembled, snapshot, "posted", posting_ref=reference
    )
    confirmation["posting"] = posting
    return confirmation, {reference["id"]: posting}


def not_required_confirmation(assembled, snapshot):
    return make_confirmation(assembled, snapshot, "notRequired")


def write_example(directory):
    """Generate the committed fictional example and its opening store."""
    materials = build_materials("2026-12")
    write_materials(directory, materials)
    store_dir = os.path.join(directory, "snapshot-store")
    seed_opening(store_dir, materials)
    # Persist the stored (basis-ref injected) opening so --opening re-seeds it.
    store = make_store(store_dir, materials["asset-ledger.json"])
    opening = store.read_effective("2026-11")
    _write_json(os.path.join(directory, "opening-snapshot.json"), opening.raw)
    _write_json(
        os.path.join(directory, "opening-confirmation.json"),
        materials["opening-confirmation.json"],
    )
    import enterprise_month_end as entry

    assembled, _store, _ledger, _policy, _identity = entry._prepare(
        directory, store_dir, None, None, EXEC_2026_12, start_of("2026-12")
    )
    entry._write_json(
        os.path.join(directory, "month-end-result.json"), assembled.result.to_dict()
    )
    entry._write_json(
        os.path.join(directory, "execution-record.json"),
        assembled.result.execution_record.to_dict(),
    )
    if assembled.result.candidate_vouchers:
        entry._write_json(
            os.path.join(directory, "voucher.json"),
            assembled.result.candidate_vouchers[0].to_dict(),
        )
    outcome = assembled.holder.get("outcome")
    if outcome is not None and outcome.professional is not None:
        entry._write_json(
            os.path.join(directory, "depreciation-result.json"), outcome.professional
        )
    return assembled


def module_source(ledger_raw, policy_raw, period_id):
    """Return the module-owned source projection used by the evidence."""
    ledger = depreciation.AssetLedger.from_mapping(ledger_raw)
    dep_policy = depreciation.DepreciationPolicy.from_mapping(policy_raw)
    return depreciation.AssetSource(ledger, dep_policy, period_id).to_dict()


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
    """Return materials for a same-month rerun that declares the prior result."""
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
        basis["reason"] = "fictional review found no postable amount"
        basis.pop("inTransit", None)
    review["basisRef"]["sha256"] = sha256_hex(basis)
    rerun = copy.deepcopy(materials)
    rerun["review.json"] = review
    rerun["review-evidence.json"] = {basis_id: basis}
    rerun["history.json"] = [history_item(result, materials, source_raw, prior_raw)]
    return rerun


def custom_opening(ledger_raw, policy_raw, period_id, mutate):
    """Build an opening pair whose content is changed by ``mutate``."""
    snapshot, confirmation = opening_objects(ledger_raw, policy_raw, period_id)
    content = copy.deepcopy(snapshot["content"])
    mutate(content)
    snapshot["content"] = content
    confirmation["contentSha256"] = sha256_hex(content)
    return snapshot, confirmation


def book_confirmed_opening(ledger_raw, policy_raw, period_id, cumulative_text):
    """Build an opening pair carrying an explicit book-confirmed cumulative.

    The schedule-derived fields are kept; only the cumulative and its derived
    net book value are replaced, which models a real general-ledger opening that
    differs from the theoretical straight-line amount.
    """
    snapshot, confirmation = opening_objects(ledger_raw, policy_raw, period_id)
    content = copy.deepcopy(snapshot["content"])
    scale = _accounting_policy().scale
    opening = parse_amount_text(cumulative_text, "/openingCumulativeDepreciation")
    cost = parse_amount_text(content["originalCost"], "/originalCost")
    content["cumulativeDepreciation"] = mer.format_amount(opening, scale)
    content["netBookValue"] = mer.format_amount(cost - opening, scale)
    snapshot["content"] = content
    confirmation["contentSha256"] = sha256_hex(content)
    return snapshot, confirmation


def seed_raw_opening(store_dir, ledger_raw, snapshot, confirmation):
    return make_store(store_dir, ledger_raw).seed_opening(snapshot, confirmation)

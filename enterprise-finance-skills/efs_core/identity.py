"""Stable business identity and digest construction."""

from .canonical import sha256_hex

KEY_PREFIX = "efs-key-v1"
INPUT_PREFIX = "efs-input-v1"


def business_id(company_id, ledger_id, period_id, module, source_system, source_id):
    """H(["efs-key-v1", companyId, ledgerId, periodId, module, sourceSystem, sourceId])."""
    return sha256_hex(
        [KEY_PREFIX, company_id, ledger_id, period_id, module, source_system, source_id]
    )


def voucher_id(execution_id, slot):
    return "%s/%s" % (execution_id, slot)


def evidence_entry(role, obj):
    return {"role": role, "sha256": sha256_hex(obj)}


def build_evidence(materials):
    """Build role-sorted evidence entries from a ``role -> object`` mapping."""
    return [
        {"role": role, "sha256": sha256_hex(materials[role])}
        for role in sorted(materials)
    ]


def input_sha256(business, currency, module_version, evidence):
    """H(["efs-input-v1", businessId, currency, moduleVersion, evidence minus company/review])."""
    participating = [
        entry for entry in evidence if entry["role"] not in ("company", "review")
    ]
    return sha256_hex(
        [INPUT_PREFIX, business, currency, module_version, participating]
    )


def output_sha256(details, candidate_vouchers, issues):
    """H([details, candidateVouchers, issues]); excludes the record itself."""
    return sha256_hex([details, candidate_vouchers, issues])

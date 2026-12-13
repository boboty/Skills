"""EFS-01 public layer: strict contexts, exact money and stable identities.

The package is standard-library only and never imports a business module.
"""

from .amounts import (
    format_amount,
    parse_amount_text,
    parse_delta_text,
    quantize_amount,
    quantize_text,
    rounding_delta,
    sum_amount_texts,
    sum_decimals,
)
from .canonical import canonical_bytes, canonical_json_text, sha256_hex
from .contexts import (
    Account,
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    SourceDocument,
    WorkspaceBinding,
    check_binding,
    check_contexts,
    resolve_account,
)
from .errors import EfsError
from .execution import ExecutionRecord
from .identity import (
    build_evidence,
    business_id,
    evidence_entry,
    input_sha256,
    output_sha256,
    voucher_id,
)
from .jsonstrict import load_bytes, load_path, loads
from .voucher import (
    Entry,
    Voucher,
    build_candidate_voucher,
    parse_voucher,
    validate_entry_set,
    validate_voucher_against_context,
)

__version__ = "1.0.0"

__all__ = [
    "Account",
    "AccountingPeriod",
    "AccountingPolicy",
    "ChartOfAccounts",
    "Company",
    "Entry",
    "EfsError",
    "ExecutionRecord",
    "SourceDocument",
    "Voucher",
    "WorkspaceBinding",
    "build_candidate_voucher",
    "build_evidence",
    "business_id",
    "canonical_bytes",
    "canonical_json_text",
    "check_binding",
    "check_contexts",
    "evidence_entry",
    "format_amount",
    "input_sha256",
    "load_bytes",
    "load_path",
    "loads",
    "output_sha256",
    "parse_amount_text",
    "parse_delta_text",
    "parse_voucher",
    "quantize_amount",
    "quantize_text",
    "resolve_account",
    "rounding_delta",
    "sha256_hex",
    "sum_amount_texts",
    "sum_decimals",
    "validate_entry_set",
    "validate_voucher_against_context",
    "voucher_id",
]

#!/usr/bin/env python3
"""Standalone payroll accrual entry point.

Two equivalent surfaces live here:

* The batch product path (``basis`` / ``accrue`` subcommands) remembers the
  reusable policy, account mapping and department attribution, computes one
  period from a single batch JSON document and writes the candidate vouchers.
* The legacy explicit-materials path (``--input/--output/--verify``) is kept
  byte-compatible for existing records.

Neither path scans a user directory, reads an employee record, posts a voucher,
pays anyone or computes individual income tax / social-insurance rates.

Batch first use (one invocation remembers, computes and writes the vouchers)::

    python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
        --period 2026-12 --input payroll.json --save-basis \
        --state DIR --out OUT

Reusable facts::

    python3 -I -B -S <skill>/scripts/payroll_accrual.py basis \
        --action init|update|show --state DIR [--input JSON] [--out OUT]

Legacy candidate result::

    python3 -I -B -S <skill>/scripts/payroll_accrual.py \
        --input DIR --output result.json \
        --execution-id 00000000-0000-4000-8000-000000000001 \
        --started-at 2026-12-31T10:00:00Z

Re-verify a recorded legacy result against the same materials::

    python3 -I -B -S <skill>/scripts/payroll_accrual.py \
        --input DIR --verify result.json
"""

import argparse
import datetime
import json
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
import payroll_batch  # noqa: E402
from efs_core import errors as E  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core.errors import EfsError, fail  # noqa: E402
from efs_core.jsonstrict import load_path  # noqa: E402
from payroll_engine import (  # noqa: E402
    MODULE,
    MODULE_VERSION,
    evaluate_payroll,
    verify_payroll_result,
)
from payroll_history import parse_payroll_history  # noqa: E402
from payroll_source import (  # noqa: E402
    PayrollSource,
    parse_payroll_evidence,
)

REQUIRED_FILES = (
    "workspace-binding.json",
    "company.json",
    "accounting-policy.json",
    "chart-of-accounts.json",
    "accounting-period.json",
    "payroll-source.json",
    "payroll-evidence.json",
    "review.json",
    "review-evidence.json",
    "history.json",
)


def _read(directory, name):
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/" + name, "required material file is missing")
    return load_path(path)


def load_bundle(directory):
    """Parse one explicit payroll material directory."""
    binding = WorkspaceBinding.from_mapping(_read(directory, "workspace-binding.json"))
    company = Company.from_mapping(_read(directory, "company.json"))
    policy = AccountingPolicy.from_mapping(_read(directory, "accounting-policy.json"))
    chart = ChartOfAccounts.from_mapping(_read(directory, "chart-of-accounts.json"))
    period = AccountingPeriod.from_mapping(_read(directory, "accounting-period.json"))
    source = PayrollSource.from_mapping(_read(directory, "payroll-source.json"))
    evidence_table = parse_payroll_evidence(
        _read(directory, "payroll-evidence.json")
    )
    review = mer.parse_review(_read(directory, "review.json"))
    review_evidence = mer.parse_review_evidence(
        _read(directory, "review-evidence.json")
    )
    history = parse_payroll_history(_read(directory, "history.json"))
    confirmation = evidence_table.get(source.confirmation_ref.id)
    return {
        "binding": binding,
        "company": company,
        "policy": policy,
        "chart": chart,
        "period": period,
        "source": source,
        "confirmation": confirmation,
        "review": review,
        "review_evidence": review_evidence,
        "history": history,
    }


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _write_result(result, path):
    text = json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
    if path is None:
        sys.stdout.write(text)
        return
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temporary, path)


def _legacy_main(argv=None):
    parser = argparse.ArgumentParser(
        prog="payroll_accrual.py",
        description=(
            "Generate or re-verify one legacy payroll accrual result, or use "
            "the batch basis/accrue subcommands."
        ),
    )
    parser.add_argument("--input", metavar="DIR", help="explicit material directory")
    parser.add_argument("--output", metavar="FILE", help="write the result here")
    parser.add_argument(
        "--verify",
        metavar="FILE",
        help="re-verify a recorded result against the same materials",
    )
    parser.add_argument(
        "--execution-id",
        help="explicit lowercase UUID v4 for this attempt",
    )
    parser.add_argument(
        "--started-at",
        help="explicit UTC start time YYYY-MM-DDTHH:MM:SSZ",
    )
    args = parser.parse_args(argv)
    if not args.input:
        sys.stderr.write("EFS_USAGE: --input DIR is required\n")
        return 3
    try:
        bundle = load_bundle(args.input)
        if args.verify:
            recorded = mer.parse_month_end_result(load_path(args.verify))
            summary = verify_payroll_result(
                bundle["binding"],
                bundle["company"],
                bundle["policy"],
                bundle["chart"],
                bundle["period"],
                bundle["source"],
                bundle["confirmation"],
                bundle["review"],
                bundle["review_evidence"],
                bundle["history"],
                recorded,
            )
            print("EFS-04 payroll verification: OK")
            print(
                "businessId=%s executionId=%s status=%s decision=%s details=%d candidates=%d issues=%d moduleVersion=%s"
                % (
                    summary["businessId"],
                    summary["executionId"],
                    summary["status"],
                    summary["decision"],
                    summary["details"],
                    summary["candidates"],
                    summary["issues"],
                    summary["moduleVersion"],
                )
            )
            print(
                "materials reproduce the recorded result; candidate status is not a posting"
            )
            return 0
        execution_id = args.execution_id or str(uuid.uuid4())
        started_at = args.started_at or _utc_now()
        result = evaluate_payroll(
            bundle["binding"],
            bundle["company"],
            bundle["policy"],
            bundle["chart"],
            bundle["period"],
            bundle["source"],
            bundle["confirmation"],
            bundle["review"],
            bundle["review_evidence"],
            bundle["history"],
            execution_id=execution_id,
            started_at=started_at,
            module=MODULE,
            module_version=MODULE_VERSION,
        )
        _write_result(result, args.output)
        record = result.execution_record
        sys.stderr.write(
            "EFS-04 payroll accrual: status=%s decision=%s details=%d candidates=%d issues=%d\n"
            % (
                record.status,
                record.decision,
                len(result.details),
                len(result.candidate_vouchers),
                len(result.issues),
            )
        )
        sys.stderr.write(
            "candidates are unposted; external confirmation is separate from this result\n"
        )
        return 0
    except EfsError as error:
        sys.stderr.write(
            "EFS_PAYROLL_FAILED code=%s path=%s message=%s\n"
            % (error.code, error.path, error.message)
        )
        print("decision=rejected")
        return 2
    except Exception:  # pragma: no cover - never echo input values
        sys.stderr.write(
            "EFS_PAYROLL_FAILED code=EFS_INTERNAL path=/ message=unexpected failure\n"
        )
        print("decision=rejected")
        return 2


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in ("basis", "accrue"):
        return payroll_batch.main(arguments)
    return _legacy_main(arguments)


if __name__ == "__main__":
    sys.exit(main())

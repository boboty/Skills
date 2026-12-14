#!/usr/bin/env python3
"""EFS-03 independent generic amortization local entry point.

The entry point loads only its own bundled public code, the shared month-end
assembly and the explicit material directory given on the command line. It
never scans for data, never reads a real ledger, and never posts anything. It
does not import the fixed-asset depreciation module.

Commands (fictional materials only)::

    amortization_cli.py amortize --period YYYY-MM --out DIR [--state DIR --company ID --ledger ID] [--input F] [--save-basis]
    amortization_cli.py basis    --action init|add|update|show --state DIR [--input F] [--company ID --ledger ID] [--out DIR]
    amortization_cli.py run     --materials DIR --store DIR [--opening F --opening-confirmation F] --out DIR
    amortization_cli.py verify  --materials DIR --store DIR
    amortization_cli.py publish --materials DIR --store DIR --confirmation F
"""

import argparse
import datetime
import os
import sys
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))


def _bootstrap():
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    candidate = _HERE
    for _ in range(6):
        if os.path.isdir(os.path.join(candidate, "efs_core")):
            if candidate not in sys.path:
                sys.path.insert(0, candidate)
            return candidate
        candidate = os.path.dirname(candidate)
    raise SystemExit("EFS_LAYOUT_ERROR: bundled efs_core was not found")


_ROOT = _bootstrap()

import amortization  # noqa: E402
import amortization_batch  # noqa: E402
import month_end_assembly as assembly  # noqa: E402
import month_end_result as mer  # noqa: E402
import month_end_snapshot as snap  # noqa: E402
from efs_core import errors as E  # noqa: E402
from efs_core.canonical import canonical_bytes  # noqa: E402
from efs_core.errors import EfsError, fail  # noqa: E402
from efs_core.jsonstrict import load_path  # noqa: E402

MODULE_FILES = ("amortization-ledger.json", "amortization-policy.json")


def _read(directory, name):
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/" + name, "required material file is missing")
    return load_path(path)


def _load_module(materials):
    ledger = amortization.AmortizationLedger.from_mapping(_read(materials, "amortization-ledger.json"))
    policy = amortization.AmortizationPolicy.from_mapping(
        _read(materials, "amortization-policy.json")
    )
    return ledger, policy


def _load_bundle(materials):
    return assembly.load_bundle(
        _read(materials, "workspace-binding.json"),
        _read(materials, "company.json"),
        _read(materials, "accounting-policy.json"),
        _read(materials, "chart-of-accounts.json"),
        _read(materials, "accounting-period.json"),
        _read(materials, "review.json"),
        _read(materials, "review-evidence.json"),
        _read(materials, "history.json"),
    )


def _identity(bundle, ledger):
    company = bundle.company
    if ledger.company_id != company.company_id or ledger.ledger_id != company.ledger_id:
        fail(
            E.E_CONTEXT_MISMATCH,
            "/amortizationLedger",
            "ledger belongs to another company or ledger",
        )
    if ledger.currency != company.currency:
        fail(E.E_CONTEXT_MISMATCH, "/amortizationLedger/currency", "ledger currency differs")
    return {
        "companyId": company.company_id,
        "ledgerId": company.ledger_id,
        "currency": company.currency,
        "module": ledger.module,
        "objectId": ledger.object_id,
    }


def _seed_opening(store, opening_path, confirmation_path):
    if not opening_path or not confirmation_path:
        fail(
            snap.E_SNAPSHOT_MISSING,
            "/snapshot",
            "the first run requires an explicit opening snapshot and confirmation",
        )
    store.seed_opening(load_path(opening_path), load_path(confirmation_path))


def _snapshot_builder(identity, prior):
    def build(result, holder):
        outcome = holder.get("outcome")
        if outcome is None:
            return None
        return amortization.build_month_snapshot(
            identity,
            result.execution_record.period_id,
            result.execution_record.execution_id,
            prior,
            outcome.content,
        )

    return build


def _prepare(materials, store_root, opening_path=None, confirmation_path=None, execution_id=None, started_at=None):
    bundle = _load_bundle(materials)
    ledger, policy = _load_module(materials)
    identity = _identity(bundle, ledger)
    store = snap.SnapshotStore(
        store_root,
        identity["companyId"],
        identity["ledgerId"],
        identity["currency"],
        identity["module"],
        identity["objectId"],
    )
    period_id = bundle.period.period_id
    if store.read_effective(snap.previous_period(period_id)) is None:
        _seed_opening(store, opening_path, confirmation_path)
    prior = store.read_prior(period_id)
    if execution_id is None:
        execution_id = str(uuid.uuid4())
    if started_at is None:
        started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    source = amortization.AmortizationSource(ledger, policy, period_id)
    compute, holder = amortization.make_compute(ledger, policy, prior)
    opening = prior.raw if prior.raw["kind"] == snap.KIND_OPENING else None
    previous = prior.raw if prior.raw["kind"] == snap.KIND_MONTH else None
    assembled = assembly.assemble(
        bundle,
        source,
        ledger.module,
        amortization.MODULE_VERSION,
        execution_id,
        started_at,
        compute=compute,
        holder=holder,
        opening=opening,
        previous_material=previous,
        snapshot_builder=_snapshot_builder(identity, prior),
    )
    return assembled, store, ledger, policy, identity


def _write_json(path, obj):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(obj))
        handle.write(b"\n")


def _write_outputs(out_dir, assembled):
    result = assembled.result
    _write_json(os.path.join(out_dir, "month-end-result.json"), result.to_dict())
    _write_json(os.path.join(out_dir, "execution-record.json"), result.execution_record.to_dict())
    if result.candidate_vouchers:
        _write_json(os.path.join(out_dir, "voucher.json"), result.candidate_vouchers[0].to_dict())
    outcome = assembled.holder.get("outcome")
    if outcome is not None and outcome.professional is not None:
        _write_json(os.path.join(out_dir, "amortization-result.json"), outcome.professional)
    if assembled.snapshot_draft is not None:
        _write_json(os.path.join(out_dir, "snapshot-draft.json"), assembled.snapshot_draft)
    record = result.execution_record
    lines = [
        "status=%s" % record.status,
        "decision=%s" % record.decision,
        "businessId=%s" % record.business_id,
        "executionId=%s" % record.execution_id,
        "candidates=%d" % len(result.candidate_vouchers),
        "snapshotDraft=%s" % ("yes" if assembled.snapshot_draft is not None else "no"),
    ]
    with open(os.path.join(out_dir, "summary.txt"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _shell_run(args):
    assembled, store, _ledger, _policy, _identity = _prepare(
        args.materials,
        args.store,
        args.opening,
        args.opening_confirmation,
        args.execution_id,
        args.started_at,
    )
    existing = store.read_effective(assembled.bundle.period.period_id)
    if existing is not None:
        known = {
            item.result.execution_record.execution_id
            for item in assembled.bundle.history
        }
        if existing.raw["executionId"] not in known:
            fail(
                snap.E_SNAPSHOT_ALREADY_PUBLISHED,
                "/snapshot",
                "the month was already confirmed; supply its result as explicit history",
            )
    _write_outputs(args.out, assembled)
    record = assembled.result.execution_record
    print("EFS-03 run: status=%s decision=%s candidates=%d" % (
        record.status, record.decision, len(assembled.result.candidate_vouchers)
    ))
    print("snapshot draft is pending explicit confirmation")
    return 0


def _shell_verify(args):
    recorded = mer.parse_month_end_result(_read(args.materials, "month-end-result.json"))
    record = recorded.execution_record
    assembled, _store, _ledger, _policy, _identity = _prepare(
        args.materials,
        args.store,
        args.opening,
        args.opening_confirmation,
        record.execution_id,
        record.started_at,
    )
    recomputed = assembled.result
    if recomputed.to_dict() != recorded.to_dict():
        fail(E.E_RESULT_INCONSISTENT, "/month-end-result.json", "the recorded result does not match the recomputation")
    standalone = mer.parse_month_end_result(_read(args.materials, "month-end-result.json"))
    if standalone.execution_record != mer.ExecutionRecord.from_mapping(
        _read(args.materials, "execution-record.json")
    ):
        fail(E.E_RESULT_INCONSISTENT, "/execution-record.json", "standalone and embedded records differ")
    if recomputed.candidate_vouchers:
        standalone_voucher = mer.parse_voucher(_read(args.materials, "voucher.json"))
        if standalone_voucher != recomputed.candidate_vouchers[0]:
            fail(E.E_RESULT_INCONSISTENT, "/voucher.json", "standalone and embedded vouchers differ")
    outcome = assembled.holder.get("outcome")
    if outcome is not None and outcome.professional is not None:
        recorded_professional = _read(args.materials, "amortization-result.json")
        if recorded_professional != outcome.professional:
            fail(E.E_RESULT_INCONSISTENT, "/amortization-result.json", "the professional result does not match")
    print("EFS-03 verify: OK")
    print("status=%s decision=%s candidates=%d" % (
        recomputed.execution_record.status,
        recomputed.execution_record.decision,
        len(recomputed.candidate_vouchers),
    ))
    print("materials are internally consistent; business status is not confirmed by this check")
    return 0


def _shell_publish(args):
    if args.result:
        result = mer.parse_month_end_result(load_path(args.result))
    else:
        result = mer.parse_month_end_result(_read(args.materials, "month-end-result.json"))
    record = result.execution_record
    execution_id = args.execution_id or record.execution_id
    started_at = args.started_at or record.started_at
    assembled, store, _ledger, _policy, identity = _prepare(
        args.materials,
        args.store,
        args.opening,
        args.opening_confirmation,
        execution_id,
        started_at,
    )
    if assembled.result.to_dict() != result.to_dict():
        fail(
            E.E_RESULT_INCONSISTENT,
            "/result",
            "the supplied result does not match the recomputation from the materials",
        )
    if assembled.snapshot_draft is None:
        fail(snap.E_SNAPSHOT_UNCONFIRMED, "/snapshot", "no snapshot draft can be published")
    confirmation = load_path(args.confirmation)
    evidence = (
        load_path(args.confirmation_evidence) if args.confirmation_evidence else None
    )
    correction = None
    if (
        args.correction_authorization is not None
        or args.correct_current_version is not None
        or args.correct_current_sha256 is not None
    ):
        if (
            args.correction_authorization is None
            or args.correct_current_version is None
            or args.correct_current_sha256 is None
        ):
            fail(
                E.E_INPUT_REQUIRED,
                "/correction",
                "a correction requires the authorization, the expected version and its digest",
            )
        correction = {
            "currentVersion": args.correct_current_version,
            "currentSha256": args.correct_current_sha256,
            "authorization": load_path(args.correction_authorization),
        }
    published = store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=result,
        review=assembled.bundle.review,
        confirmation_evidence=evidence,
        correction=correction,
    )
    if args.out:
        _write_outputs(args.out, assembled)
    print("EFS-03 publish: OK")
    print("periodId=%s version=%d snapshot=%s" % (
        published.period_id, published.version, published.sha256
    ))
    return 0


def _parser():
    parser = argparse.ArgumentParser(
        prog="amortization_cli.py",
        description="Run, verify or publish one fictional generic amortization month.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "verify", "publish"):
        item = sub.add_parser(name)
        item.add_argument("--materials", required=True, help="explicit material directory")
        item.add_argument("--store", required=True, help="controlled snapshot store root")
        item.add_argument("--opening", help="explicit opening snapshot file")
        item.add_argument("--opening-confirmation", help="opening confirmation file")
        item.add_argument("--execution-id", help="override the execution UUID")
        item.add_argument("--started-at", help="override the UTC start timestamp")
        if name == "run":
            item.add_argument("--out", required=True, help="output directory")
        if name == "publish":
            item.add_argument("--confirmation", required=True, help="period-close confirmation file")
            item.add_argument("--out", help="optional output directory")
            item.add_argument(
                "--confirmation-evidence",
                help="explicit external confirmation evidence (posting/adjustment table)",
            )
            item.add_argument("--result", help="result file to publish (default: materials/month-end-result.json)")
            item.add_argument(
                "--correction-authorization",
                help="explicit external correction authorization file",
            )
            item.add_argument(
                "--correct-current-version",
                type=int,
                help="expected current version number of the month to correct",
            )
            item.add_argument(
                "--correct-current-sha256",
                help="expected current version snapshot digest of the month to correct",
            )
    basis = sub.add_parser(
        "basis", help="remember, add, update or show the account-set amortization basis"
    )
    basis.add_argument(
        "--action", required=True, choices=amortization_batch.ACTIONS,
        help="init | add | update | show",
    )
    basis.add_argument("--state", required=True, help="explicit business memory root")
    basis.add_argument("--input", help="explicit batch basis or delta JSON file")
    basis.add_argument("--company", help="company id (required for show)")
    basis.add_argument("--ledger", help="ledger id (required for show)")
    basis.add_argument("--out", help="optional output directory")
    amortize = sub.add_parser(
        "amortize", help="compute one period of batch amortization and a candidate voucher"
    )
    amortize.add_argument("--period", required=True, help="target period YYYY-MM")
    amortize.add_argument("--out", required=True, help="output directory")
    amortize.add_argument("--state", help="explicit business memory root")
    amortize.add_argument("--company", help="company id")
    amortize.add_argument("--ledger", help="ledger id")
    amortize.add_argument("--input", help="first-import batch JSON file")
    amortize.add_argument(
        "--save-basis",
        action="store_true",
        help="remember the --input basis for this company and ledger",
    )
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.command == "basis":
            return amortization_batch.run_basis(args)
        if args.command == "amortize":
            return amortization_batch.run_amortize(args)
        if args.command == "run":
            return _shell_run(args)
        if args.command == "verify":
            return _shell_verify(args)
        return _shell_publish(args)
    except EfsError as error:
        sys.stderr.write(
            "EFS_VERIFY_FAILED code=%s path=%s message=%s\n"
            % (error.code, error.path, error.message)
        )
        print("decision=rejected")
        return 2


if __name__ == "__main__":
    sys.exit(main())

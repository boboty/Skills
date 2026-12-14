#!/usr/bin/env python3
"""Concrete counterexample regression for the EFS-A03 delivery layer (R4).

Retains every R3 case (local confirmation never upgrades, posted-claim rejection,
candidate/evidence boundaries, synthetic 无需处理) and adds R4 fidelity cases:
source deletion, full pack-projection tampering (execution/identity/source/
professionalStatus/summary/details/candidates/stateBasis/rawFiles/evidenceIndex),
standalone execution-record / voucher / summary artifact tampering, raw inventory
omission or duplication, and blocked/conflict/rejected with candidates.

Writes only to a temporary directory and the requested output directory.
Standard library only (Python 3.9+).
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DELIVERY = os.path.dirname(HERE)
SAMPLE = os.path.join(DELIVERY, "sample")
CONVERT = os.path.join(HERE, "delivery_convert.py")
CHECK = os.path.join(HERE, "delivery_check.py")

IDENTITY = {"companyId": "demo-joint-01", "ledgerId": "ledger-joint-001",
            "currency": "CNY", "periodId": "2026-12"}
DEP_RAW = os.path.join(SAMPLE, "raw", "depreciation")
DEP_MAT = os.path.join(SAMPLE, "materials", "depreciation")
PER_RAW = os.path.join(SAMPLE, "raw", "periodic")
PER_MAT = os.path.join(SAMPLE, "materials", "periodic-accrual")
PROFESSIONAL = {
    "depreciation": "depreciation-result.json",
    "amortization": "amortization-result.json",
    "periodic": "periodic-accrual-result.json",
}


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def dump(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def canonical_sha256(value):
    text = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def raw_specs(raw_dir, professional):
    base = os.path.join(raw_dir, "")
    return [
        {"role": "result", "path": os.path.join(raw_dir, "month-end-result.json")},
        {"role": "professional", "path": os.path.join(raw_dir, professional)},
        {"role": "executionRecord", "path": os.path.join(raw_dir, "execution-record.json")},
        {"role": "voucher", "path": os.path.join(raw_dir, "voucher.json")},
        {"role": "snapshot", "path": os.path.join(raw_dir, "snapshot-draft.json")},
        {"role": "summary", "path": os.path.join(raw_dir, "summary.txt")},
    ]


def dep_run(raw_dir=DEP_RAW):
    return {
        "runId": "r1", "module": "fixed-asset-depreciation",
        "label": "固定资产折旧", "actionIds": ["EFS-ACT-01"],
        "entryPoint": "scripts/enterprise_month_end.py",
        "pattern": "month-end", "raw": raw_dir,
        "resultFile": "month-end-result.json",
        "professionalFile": PROFESSIONAL["depreciation"],
        "materials": DEP_MAT, "objectId": "asset-joint-01",
        "rawFiles": raw_specs(raw_dir, PROFESSIONAL["depreciation"]),
    }


def periodic_run(raw_dir=PER_RAW, synthetic=False, note=None):
    run = {
        "runId": "r1", "module": "periodic-expense-accrual",
        "label": "周期计提", "actionIds": ["EFS-ACT-06"],
        "entryPoint": "scripts/periodic_accrual.py", "pattern": "month-end",
        "raw": raw_dir, "resultFile": "month-end-result.json",
        "professionalFile": PROFESSIONAL["periodic"],
        "materials": PER_MAT, "objectId": "expense-item-joint-01",
        "rawFiles": raw_specs(raw_dir, PROFESSIONAL["periodic"]),
    }
    if synthetic:
        run["synthetic"] = True
        run["note"] = note or "仅覆盖展示规则，不是真实入口执行"
    return run


def manifest(run, confirmations=None):
    return {
        "schemaVersion": "efs/delivery-manifest/v1",
        "task": {"taskId": "fixture", "taskNumber": 10,
                 "title": "R4 counterexample regression", "baseline": "d10e88d",
                 "scope": "R4 regression"},
        "identity": dict(IDENTITY),
        "runs": [run],
        "authoritativeConfirmations": confirmations or [],
        "notApplicable": [{"actionId": action, "action": action, "reason": "fixture"}
                          for action in ("EFS-ACT-08", "EFS-ACT-09", "EFS-ACT-10",
                                         "EFS-ACT-11", "EFS-ACT-13", "EFS-ACT-14")],
    }


def posting(raw_dir=DEP_RAW):
    result = load(os.path.join(raw_dir, "month-end-result.json"))
    return {
        "kind": "posting",
        "companyId": IDENTITY["companyId"],
        "ledgerId": IDENTITY["ledgerId"],
        "periodId": IDENTITY["periodId"],
        "currency": IDENTITY["currency"],
        "businessId": result["executionRecord"]["businessId"],
        "executionId": result["executionRecord"]["executionId"],
        "postedAt": "2026-12-31T10:30:00Z",
        "voucherNumbers": ["FICT-DEP-2026-12-0001"],
        "entries": [
            {"slot": voucher["slot"], "accountCode": entry["accountCode"],
             "side": entry["side"], "amount": entry["amount"]}
            for voucher in result["candidateVouchers"]
            for entry in voucher["entries"]
        ],
    }


def confirmation_full(raw_dir=DEP_RAW):
    result = load(os.path.join(raw_dir, "month-end-result.json"))
    snapshot = load(os.path.join(raw_dir, "snapshot-draft.json"))
    ref = posting(raw_dir)
    return {
        "runId": "r1", "authoritative": True, "external": True,
        "confirmation": {
            "schemaVersion": "efs/snapshot-confirmation/v1",
            "id": "fixture-confirmation-0001", "kind": "period-close",
            "companyId": IDENTITY["companyId"], "ledgerId": IDENTITY["ledgerId"],
            "currency": IDENTITY["currency"], "module": "fixed-asset-depreciation",
            "objectId": "asset-joint-01", "periodId": IDENTITY["periodId"],
            "contentSha256": canonical_sha256(snapshot["content"]),
            "confirmedAt": "2026-12-31T10:45:00Z",
            "resultSha256": canonical_sha256(result),
            "financialStatus": "posted",
            "postingRef": {"id": "fixture-posting-0001",
                           "sha256": canonical_sha256(ref)},
            "posting": ref, "unresolvedMatters": [],
        },
    }


def confirmation_minimal(raw_dir=DEP_RAW):
    return {
        "runId": "r1", "authoritative": True, "external": True,
        "financialStatus": "posted", "unresolvedMatters": [],
        "posting": posting(raw_dir),
    }


def run_tool(tool, args):
    return subprocess.run([sys.executable, "-I", "-B", "-S", tool] + args,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True)


def execute_case(root, name, manifest_obj, tamper_pack=None, tamper_raw=None,
                 mutate_manifest=None):
    directory = os.path.join(root, name)
    os.makedirs(directory)
    if tamper_raw is not None:
        tamper_raw()
    if mutate_manifest is not None:
        mutate_manifest(manifest_obj)
    manifest_path = os.path.join(directory, "manifest.json")
    dump(manifest_path, manifest_obj)
    out = os.path.join(directory, "out")
    conv = run_tool(CONVERT, ["--manifest", manifest_path, "--out", out])
    pack_path = os.path.join(out, "delivery-pack.json")
    if conv.returncode != 0 or not os.path.isfile(pack_path):
        return {"case": name, "convert_rc": conv.returncode,
                "convert_stderr": conv.stderr.strip(), "pack": None}
    pack = load(pack_path)
    if tamper_pack is not None:
        tamper_pack(pack)
        dump(pack_path, pack)
    chk = run_tool(CHECK, ["--manifest", manifest_path, "--pack", pack_path,
                           "--out", out])
    checks_path = os.path.join(out, "checks.json")
    failed = []
    verdict = None
    if os.path.isfile(checks_path):
        data = load(checks_path)
        verdict = data["verdict"]
        failed = sorted({item["id"] for item in data["checks"]
                         if item["status"] == "fail"})
    return {"case": name, "convert_rc": conv.returncode,
            "convert_stderr": conv.stderr.strip(), "pack": pack,
            "check_rc": chk.returncode, "verdict": verdict, "failed": failed}


def observed_state(result):
    pack = result.get("pack")
    return pack["runs"][0]["displayState"] if pack else None


def main(argv=None):
    parser = argparse.ArgumentParser(description="EFS-A03 counterexample regression")
    parser.add_argument("--out", help="directory to write regression-report.json")
    args = parser.parse_args(argv)
    root = tempfile.mkdtemp(prefix="efs-a03-regression-")
    cases = []
    try:
        def expect(name, manifest_obj, want_state, want_verdict,
                   tamper_pack=None, tamper_raw=None, mutate_manifest=None,
                   want_failed=None, want_synthetic=None,
                   want_convert_nonzero=False):
            result = execute_case(root, name, manifest_obj, tamper_pack,
                                  tamper_raw, mutate_manifest)
            if want_convert_nonzero:
                ok = result.get("convert_rc") not in (0, None)
            else:
                ok = (observed_state(result) == want_state
                      and result.get("verdict") == want_verdict)
                if want_failed:
                    ok = ok and want_failed in (result.get("failed") or [])
                if want_synthetic is not None and result.get("pack"):
                    ok = ok and bool(result["pack"]["runs"][0].get("synthetic")) is True
            cases.append({
                "case": name, "want_state": want_state,
                "observed_state": observed_state(result),
                "want_verdict": ("non-zero convert" if want_convert_nonzero
                                 else want_verdict),
                "observed_verdict": result.get("verdict"),
                "observed_convert_rc": result.get("convert_rc"),
                "expected_failed": want_failed, "ok": ok,
            })
            return result

        def copy_run_raw(name, source):
            target = os.path.join(root, name + "-raw")
            shutil.copytree(source, target)
            return target

        # --- R3 retained: candidate, local confirmation never upgrades. ----
        expect("clean-candidate", manifest(dep_run()), "已生成候选", "PASS")
        expect("full-local-confirmation-ignored",
               manifest(dep_run(), [confirmation_full()]),
               "已生成候选", "PASS")
        expect("minimal-local-confirmation-ignored",
               manifest(dep_run(), [confirmation_minimal()]),
               "已生成候选", "PASS")

        def claim_posted(pack):
            pack["runs"][0]["displayState"] = "已确认入账"

        expect("tamper-claim-posted-no-confirmation", manifest(dep_run()),
               "已确认入账", "FAIL", tamper_pack=claim_posted,
               want_failed="run:r1:posted-not-allowed")
        expect("tamper-claim-posted-with-confirmation",
               manifest(dep_run(), [confirmation_full()]),
               "已确认入账", "FAIL", tamper_pack=claim_posted,
               want_failed="run:r1:posted-not-allowed")

        def tamper_amount(pack):
            pack["runs"][0]["candidates"][0]["entries"][0]["amount"] = "1901.00"

        expect("tamper-candidate-amount", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_amount,
               want_failed="run:r1:projection:candidates")

        def tamper_duplicate(pack):
            pack["runs"][0]["candidates"].append(
                dict(pack["runs"][0]["candidates"][0]))

        expect("tamper-duplicate-slot", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_duplicate,
               want_failed="run:r1:projection:candidates")

        def tamper_boundary(pack):
            pack["boundary"]["noFormalImport"] = False

        expect("tamper-boundary", manifest(dep_run()), "已生成候选", "FAIL",
               tamper_pack=tamper_boundary,
               want_failed="pack:boundary:noFormalImport")

        def tamper_authority_field(pack):
            pack["authority"] = {"accepted": True}

        expect("tamper-authority-field", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_authority_field,
               want_failed="pack:no-authority-field")

        def tamper_review_applied(pack):
            pack["reviewMaterials"]["appliedToDisplay"] = True

        expect("tamper-review-applied",
               manifest(dep_run(), [confirmation_full()]),
               "已生成候选", "FAIL", tamper_pack=tamper_review_applied,
               want_failed="pack:review-materials")

        # --- R3 retained: blocked / delta / zero / synthetic noneed. -------
        blocked_raw = copy_run_raw("blocked", PER_RAW)

        def block_raw():
            data = load(os.path.join(blocked_raw, "month-end-result.json"))
            data["executionRecord"]["status"] = "blocked"
            data["issues"] = [{"code": "X", "severity": "blocking",
                               "path": "/", "message": "blocked"}]
            dump(os.path.join(blocked_raw, "month-end-result.json"), data)

        expect("blocked-with-candidates", manifest(periodic_run(blocked_raw)),
               "阻断", "FAIL", tamper_raw=block_raw,
               want_failed="run:r1:blocked-no-candidates")

        delta_raw = copy_run_raw("delta", DEP_RAW)

        def make_delta():
            data = load(os.path.join(delta_raw, "month-end-result.json"))
            data["details"][0]["amount"] = "1900.01"
            data["details"][0]["rawAmount"] = "1900.00"
            data["details"][0]["roundingDelta"] = "0.01"
            data["candidateVouchers"][0]["entries"][0]["amount"] = "1900.01"
            data["candidateVouchers"][0]["entries"][1]["amount"] = "1900.01"
            dump(os.path.join(delta_raw, "month-end-result.json"), data)
            voucher = load(os.path.join(delta_raw, "voucher.json"))
            for entry in voucher["entries"]:
                entry["amount"] = "1900.01"
            dump(os.path.join(delta_raw, "voucher.json"), voucher)

        expect("nonzero-delta", manifest(dep_run(delta_raw)), "待复核",
               "PASS", tamper_raw=make_delta)

        zero_run = {
            "runId": "r1", "module": "profit-close", "label": "损益结转",
            "actionIds": ["EFS-ACT-07"], "entryPoint": "scripts/profit_close.py",
            "pattern": "profit-close-payload",
            "raw": os.path.join(SAMPLE, "raw", "profit_close", "zero-balance.json"),
            "materials": os.path.join(SAMPLE, "materials", "profit-close",
                                      "bundle-zero.json"),
            "objectId": "profit-close-2026-12",
            "rawFiles": [{"role": "payload",
                          "path": os.path.join(SAMPLE, "raw", "profit_close",
                                               "zero-balance.json")}],
        }
        expect("profit-close-zero", manifest(zero_run), "已计算", "PASS")

        noneed_raw = copy_run_raw("noneed", PER_RAW)

        def make_noneed():
            data = load(os.path.join(noneed_raw, "month-end-result.json"))
            data["candidateVouchers"] = []
            data["details"] = []
            data["issues"] = []
            data["executionRecord"]["status"] = "success"
            data["executionRecord"]["decision"] = "new"
            dump(os.path.join(noneed_raw, "month-end-result.json"), data)
            professional = load(os.path.join(noneed_raw,
                                             PROFESSIONAL["periodic"]))
            professional["schedule"]["currentStatus"] = "expired"
            professional["computation"]["periodAccrual"] = "0.00"
            professional["status"] = "expired"
            dump(os.path.join(noneed_raw, PROFESSIONAL["periodic"]), professional)
            voucher_path = os.path.join(noneed_raw, "voucher.json")
            if os.path.isfile(voucher_path):
                os.remove(voucher_path)
            summary_path = os.path.join(noneed_raw, "summary.txt")
            with open(summary_path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
            updated = []
            for line in lines:
                if line.startswith("candidates="):
                    updated.append("candidates=0")
                elif line.startswith("accrualStatus="):
                    updated.append("accrualStatus=expired")
                else:
                    updated.append(line)
            with open(summary_path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(updated) + "\n")

        def noneed_manifest_mutation(value):
            value["runs"][0]["rawFiles"] = [
                spec for spec in value["runs"][0]["rawFiles"]
                if spec["role"] != "voucher"]

        expect("noneed-synthetic-rule-coverage",
               manifest(periodic_run(noneed_raw, synthetic=True)),
               "无需处理", "PASS", tamper_raw=make_noneed,
               mutate_manifest=noneed_manifest_mutation,
               want_synthetic=True)

        def clear_synthetic(pack):
            pack["runs"][0]["synthetic"] = False

        expect("tamper-synthetic-flag",
               manifest(periodic_run(noneed_raw, synthetic=True)),
               "无需处理", "FAIL", tamper_raw=make_noneed,
               mutate_manifest=noneed_manifest_mutation,
               tamper_pack=clear_synthetic,
               want_failed="run:r1:projection:synthetic")

        # --- R4: source must be present and bound. ------------------------
        source_raw = copy_run_raw("source-missing", DEP_RAW)

        def delete_source():
            data = load(os.path.join(source_raw, "month-end-result.json"))
            data["executionRecord"].pop("sourceSystem", None)
            data["executionRecord"].pop("sourceId", None)
            dump(os.path.join(source_raw, "month-end-result.json"), data)

        expect("raw-source-deleted", manifest(dep_run(source_raw)),
               "已生成候选", "FAIL", tamper_raw=delete_source,
               want_failed="run:r1:source:system-present")

        def tamper_pack_source(pack):
            pack["runs"][0]["source"]["sourceId"] = "forged-src"

        expect("tamper-pack-source", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_pack_source,
               want_failed="run:r1:projection:source")

        # --- R4: whole pack projection is compared to raw. ----------------
        def tamper_execution_status(pack):
            pack["runs"][0]["execution"]["status"] = "posted"

        expect("tamper-pack-execution-status", manifest(dep_run()),
               "已生成候选", "FAIL", tamper_pack=tamper_execution_status,
               want_failed="run:r1:projection:execution")

        def tamper_execution_decision(pack):
            pack["runs"][0]["execution"]["decision"] = "rejected"

        expect("tamper-pack-execution-decision", manifest(dep_run()),
               "已生成候选", "FAIL", tamper_pack=tamper_execution_decision,
               want_failed="run:r1:projection:execution")

        def tamper_identity(pack):
            pack["runs"][0]["identity"]["companyId"] = "other-co"

        expect("tamper-pack-identity", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_identity,
               want_failed="run:r1:projection:identity")

        def tamper_professional_status(pack):
            pack["runs"][0]["professionalStatus"] = "posted"

        expect("tamper-pack-professional-status", manifest(dep_run()),
               "已生成候选", "FAIL", tamper_pack=tamper_professional_status,
               want_failed="run:r1:projection:professionalStatus")

        def tamper_output_sha(pack):
            pack["runs"][0]["execution"]["outputSha256"] = "0" * 64

        expect("tamper-pack-output-sha", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_output_sha,
               want_failed="run:r1:projection:execution")

        def tamper_summary(pack):
            pack["runs"][0]["summary"]["monthlyDepreciation"] = "999999.00"

        expect("tamper-pack-summary", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_summary,
               want_failed="run:r1:projection:summary")

        def tamper_state_basis(pack):
            pack["runs"][0]["stateBasis"] = ["已确认入账"]

        expect("tamper-pack-state-basis", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=tamper_state_basis,
               want_failed="run:r1:projection:stateBasis")

        def tamper_display_state(pack):
            pack["runs"][0]["displayState"] = "已计算"

        expect("tamper-pack-display-state", manifest(dep_run()), "已计算",
               "FAIL", tamper_pack=tamper_display_state,
               want_failed="run:r1:projection:displayState")

        def drop_raw_file(pack):
            pack["runs"][0]["rawFiles"] = pack["runs"][0]["rawFiles"][:-1]

        expect("tamper-pack-rawfiles-drop", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=drop_raw_file,
               want_failed="run:r1:rawFiles-verbatim")

        def drop_index_entry(pack):
            pack["evidenceIndex"] = pack["evidenceIndex"][:-1]

        expect("tamper-pack-evidence-index", manifest(dep_run()), "已生成候选",
               "FAIL", tamper_pack=drop_index_entry,
               want_failed="pack:evidence-index")

        # --- R4: manifest raw inventory problems. -------------------------
        def manifest_missing_file(value):
            value["runs"][0]["rawFiles"].append(
                {"role": "extra", "path": os.path.join(DEP_RAW, "does-not-exist.json")})

        expect("manifest-rawfiles-missing-file", manifest(dep_run()), None,
               None, mutate_manifest=manifest_missing_file,
               want_convert_nonzero=True)

        def manifest_duplicate(value):
            specs = value["runs"][0]["rawFiles"]
            specs.append(dict(specs[0]))

        expect("manifest-rawfiles-duplicate", manifest(dep_run()), None, None,
               mutate_manifest=manifest_duplicate,
               want_convert_nonzero=True)

        def manifest_omit_actual(value):
            value["runs"][0]["rawFiles"] = [
                spec for spec in value["runs"][0]["rawFiles"]
                if spec["role"] != "summary"]

        expect("manifest-rawfiles-omit-actual", manifest(dep_run()),
               "已生成候选", "FAIL", mutate_manifest=manifest_omit_actual,
               want_failed="run:r1:raw-inventory-complete")

        # --- R4: standalone artifacts must match the embedded result. -----
        artifact_raw = copy_run_raw("artifact", DEP_RAW)

        def tamper_execution_record():
            path = os.path.join(artifact_raw, "execution-record.json")
            data = load(path)
            data["status"] = "posted"
            dump(path, data)

        expect("raw-execution-record-tamper", manifest(dep_run(artifact_raw)),
               "已生成候选", "FAIL", tamper_raw=tamper_execution_record,
               want_failed="run:r1:artifact:execution-record")

        artifact_raw2 = copy_run_raw("artifact-voucher", DEP_RAW)

        def tamper_voucher():
            path = os.path.join(artifact_raw2, "voucher.json")
            data = load(path)
            data["status"] = "posted"
            dump(path, data)

        expect("raw-voucher-tamper", manifest(dep_run(artifact_raw2)),
               "已生成候选", "FAIL", tamper_raw=tamper_voucher,
               want_failed="run:r1:artifact:voucher")

        artifact_raw3 = copy_run_raw("artifact-summary", DEP_RAW)

        def tamper_summary_file():
            path = os.path.join(artifact_raw3, "summary.txt")
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text.replace("status=success", "status=warning"))

        expect("raw-summary-tamper", manifest(dep_run(artifact_raw3)),
               "已生成候选", "FAIL", tamper_raw=tamper_summary_file,
               want_failed="run:r1:artifact:summary")

        # --- R4: conflict/rejected must not carry candidates. -------------
        rejected_raw = copy_run_raw("rejected", DEP_RAW)

        def make_rejected():
            data = load(os.path.join(rejected_raw, "month-end-result.json"))
            data["executionRecord"]["decision"] = "rejected"
            dump(os.path.join(rejected_raw, "month-end-result.json"), data)

        expect("decision-rejected-with-candidates",
               manifest(dep_run(rejected_raw)), "阻断", "FAIL",
               tamper_raw=make_rejected,
               want_failed="run:r1:blocked-no-candidates")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for item in cases if item["ok"])
    report = {"schemaVersion": "efs/delivery-regression/v1",
              "total": len(cases), "passed": passed,
              "failures": len(cases) - passed, "cases": cases}
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "regression-report.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    for item in cases:
        print("%-40s state=%-8s verdict=%-5s %s"
              % (item["case"], str(item["observed_state"]),
                 str(item["observed_verdict"]), "OK" if item["ok"] else "MISMATCH"))
    print("regression: %d/%d passed" % (passed, len(cases)))
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())

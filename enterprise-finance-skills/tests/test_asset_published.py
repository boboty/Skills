"""EFS-02 actual-entry publication: posted, two months, correction and gates."""

import copy
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

from tests import asset_support as A

import month_end_result as mer
import month_end_snapshot as snap
from efs_core.canonical import sha256_hex
from efs_core.errors import EfsError
from efs_core.jsonstrict import load_bytes, load_path

ENTRY = os.path.join(
    A.ROOT, "skills", "enterprise-month-end", "scripts", "enterprise_month_end.py"
)
EXEC_2 = "77777777-7777-4777-8777-777777777777"


def _env():
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return environment


def _cli(root, *arguments):
    unrelated = os.path.join(root, "unrelated")
    os.makedirs(unrelated, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", ENTRY] + list(arguments),
        cwd=unrelated,
        env=_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _write_json(path, obj):
    from efs_core.canonical import canonical_bytes

    with open(path, "wb") as handle:
        handle.write(canonical_bytes(obj))
        handle.write(b"\n")


def _run_month(root, store, period, execution_id, status="unposted", ledger=None):
    directory = os.path.join(root, "materials-" + period)
    materials = A.build_materials(period, ledger=ledger, status=status)
    A.write_materials(directory, materials)
    out = os.path.join(root, "out-" + execution_id)
    if not os.path.isdir(os.path.join(store, A.COMPANY_ID)):
        A.seed_opening(store, materials)
    process = _cli(
        root,
        "run",
        "--materials",
        directory,
        "--store",
        store,
        "--out",
        out,
        "--execution-id",
        execution_id,
        "--started-at",
        A.start_of(period),
    )
    return directory, out, process, materials


def _publish_files(root, out, tag, status="posted"):
    result = mer.parse_month_end_result(
        load_path(os.path.join(out, "month-end-result.json"))
    )
    draft = load_path(os.path.join(out, "snapshot-draft.json"))
    holder = types.SimpleNamespace(result=result)
    if status == "posted":
        confirmation, evidence = A.posted_confirmation(holder, draft)
    else:
        confirmation = A.not_required_confirmation(holder, draft)
        evidence = None
    confirmation_path = os.path.join(root, "confirmation-" + tag + ".json")
    evidence_path = os.path.join(root, "evidence-" + tag + ".json")
    _write_json(confirmation_path, confirmation)
    if evidence is not None:
        _write_json(evidence_path, evidence)
    return result, confirmation_path, evidence_path if evidence is not None else None


def _publish(root, store, materials_dir, out, result_path, tag, status="posted"):
    _result, confirmation_path, evidence_path = _publish_files(root, out, tag, status)
    arguments = [
        "publish",
        "--materials",
        materials_dir,
        "--store",
        store,
        "--confirmation",
        confirmation_path,
        "--result",
        result_path,
    ]
    if evidence_path is not None:
        arguments += ["--confirmation-evidence", evidence_path]
    return _cli(root, *arguments)


class PublishedTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-published-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = os.path.join(self.root, "store")

    def test_two_months_through_the_real_entry(self):
        mdir, out1, run1, materials = _run_month(
            self.root, self.store, "2026-12", A.EXEC_2026_12
        )
        self.assertEqual(run1.returncode, 0, run1.stderr)
        publish1 = _publish(
            self.root,
            self.store,
            mdir,
            out1,
            os.path.join(out1, "month-end-result.json"),
            "m1",
        )
        self.assertEqual(publish1.returncode, 0, publish1.stderr)

        mdir2, out2, run2, materials2 = _run_month(
            self.root, self.store, "2027-01", A.EXEC_2027_01
        )
        self.assertEqual(run2.returncode, 0, run2.stderr)
        publish2 = _publish(
            self.root,
            self.store,
            mdir2,
            out2,
            os.path.join(out2, "month-end-result.json"),
            "m2",
        )
        self.assertEqual(publish2.returncode, 0, publish2.stderr)

        store = A.make_store(self.store, materials["asset-ledger.json"])
        january = store.read_effective("2027-01")
        december = store.read_effective("2026-12")
        self.assertEqual(january.raw["previousSha256"], december.sha256)
        self.assertEqual(store.verify_chain("2027-01").period_id, "2027-01")
        with open(
            os.path.join(store.period_dir("2027-01"), "v000001.confirmation.json"),
            "rb",
        ) as handle:
            stored = load_bytes(handle.read())
        self.assertEqual(stored["financialStatus"], "posted")
        self.assertIn("posting", stored)

    def test_correction_through_the_real_entry(self):
        _mdir, out1, run1, materials = _run_month(
            self.root, self.store, "2026-12", A.EXEC_2026_12
        )
        self.assertEqual(run1.returncode, 0, run1.stderr)
        self.assertEqual(
            _publish(
                self.root,
                self.store,
                _mdir,
                out1,
                os.path.join(out1, "month-end-result.json"),
                "v1",
            ).returncode,
            0,
        )
        store = A.make_store(self.store, materials["asset-ledger.json"])
        v1 = store.read_effective("2026-12")

        out2 = os.path.join(self.root, "out-" + EXEC_2)
        A.run_month(
            _mdir,
            self.store,
            out2,
            EXEC_2,
            A.start_of("2026-12"),
        )
        result2, confirmation_path, evidence_path = _publish_files(
            self.root, out2, "v2"
        )
        authorization = {
            "schemaVersion": "efs/snapshot-correction/v1",
            "kind": "correction",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "currency": A.CURRENCY,
            "module": A.MODULE,
            "objectId": A.ASSET_ID,
            "periodId": "2026-12",
            "currentVersion": 1,
            "currentSha256": v1.sha256,
            "currentExecutionId": A.EXEC_2026_12,
            "reason": "fictional correction",
            "authorizedAt": "2026-12-29T10:00:00Z",
        }
        authorization_path = os.path.join(self.root, "authorization.json")
        _write_json(authorization_path, authorization)
        base = [
            "publish",
            "--materials",
            _mdir,
            "--store",
            self.store,
            "--confirmation",
            confirmation_path,
            "--confirmation-evidence",
            evidence_path,
            "--result",
            os.path.join(out2, "month-end-result.json"),
            "--correction-authorization",
            authorization_path,
        ]
        stale = _cli(
            self.root,
            *base,
            "--correct-current-version",
            "9",
            "--correct-current-sha256",
            "d" * 64,
        )
        self.assertEqual(stale.returncode, 2)
        self.assertIn("EFS_SNAPSHOT_CORRECTION_INVALID", stale.stderr)
        good = _cli(
            self.root,
            *base,
            "--correct-current-version",
            "1",
            "--correct-current-sha256",
            v1.sha256,
        )
        self.assertEqual(good.returncode, 0, good.stderr)
        v2 = store.read_effective("2026-12")
        self.assertEqual(v2.version, 2)
        self.assertEqual(v2.raw["supersedes"], v1.sha256)
        self.assertEqual(store.verify_chain("2026-12").period_id, "2026-12")

    def test_closed_period_cannot_be_published(self):
        materials = A.build_materials("2026-12", status="notRequired")
        materials["accounting-period.json"]["status"] = "closed"
        directory = os.path.join(self.root, "closed")
        A.write_materials(directory, materials)
        A.seed_opening(self.store, materials)
        out = os.path.join(self.root, "closed-out")
        run = _cli(
            self.root,
            "run",
            "--materials",
            directory,
            "--store",
            self.store,
            "--out",
            out,
            "--execution-id",
            A.EXEC_2026_12,
            "--started-at",
            A.start_of("2026-12"),
        )
        self.assertEqual(run.returncode, 0)
        self.assertIn("status=blocked", run.stdout)
        result = mer.parse_month_end_result(
            load_path(os.path.join(out, "month-end-result.json"))
        )
        self.assertEqual(result.candidate_vouchers, ())
        confirmation = A.not_required_confirmation(
            types.SimpleNamespace(result=result),
            {"periodId": "2026-12", "objectId": A.ASSET_ID, "content": {}},
        )
        confirmation["contentSha256"] = sha256_hex({})
        path = os.path.join(self.root, "closed-confirmation.json")
        _write_json(path, confirmation)
        publish = _cli(
            self.root,
            "publish",
            "--materials",
            directory,
            "--store",
            self.store,
            "--confirmation",
            path,
            "--result",
            os.path.join(out, "month-end-result.json"),
        )
        self.assertEqual(publish.returncode, 2)


class AdjustmentTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-adjust-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_posted_amount_change_requires_an_explicit_adjustment(self):
        store_dir = os.path.join(self.root, "store")
        materials = A.build_materials("2026-12", status="unposted")
        directory = os.path.join(self.root, "materials")
        A.write_materials(directory, materials)
        A.seed_opening(store_dir, materials)
        first, _store, _ledger, _policy, _identity = A.run_month(
            directory,
            store_dir,
            os.path.join(self.root, "out"),
            A.EXEC_2026_12,
            A.start_of("2026-12"),
        )
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        version1 = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        with open(
            os.path.join(store.period_dir("2026-12"), "v000001.confirmation.json"),
            "rb",
        ) as handle:
            old_confirmation = snap.parse_confirmation(
                load_bytes(handle.read()), "/confirmation", require_posting=True
            )

        new_execution = "88888888-8888-4888-8888-888888888888"
        raw = copy.deepcopy(first.result.to_dict())
        raw["executionRecord"]["executionId"] = new_execution
        for detail in raw["details"]:
            detail["rawAmount"] = "1800.00"
            detail["amount"] = "1800.00"
            detail["roundingDelta"] = "0"
        for voucher in raw["candidateVouchers"]:
            voucher["executionId"] = new_execution
            voucher["voucherId"] = new_execution + "/" + voucher["slot"]
            for entry in voucher["entries"]:
                entry["amount"] = "1800.00"
        raw["executionRecord"]["outputSha256"] = mer.output_sha256(
            raw["details"], raw["candidateVouchers"], raw["issues"]
        )
        second = mer.parse_month_end_result(raw)
        posting = A.posting_object(second, period_id="2026-12")
        reference = {
            "id": "posting-2026-12",
            "sha256": sha256_hex(posting),
        }
        confirmation2 = copy.deepcopy(confirmation)
        confirmation2["postingRef"] = reference
        confirmation2["posting"] = posting
        confirmation2["resultSha256"] = sha256_hex(second.to_dict())
        draft2 = copy.deepcopy(first.snapshot_draft)
        draft2["executionId"] = new_execution
        evidence2 = {reference["id"]: posting}
        authorization = {
            "schemaVersion": "efs/snapshot-correction/v1",
            "kind": "correction",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "currency": A.CURRENCY,
            "module": A.MODULE,
            "objectId": A.ASSET_ID,
            "periodId": "2026-12",
            "currentVersion": 1,
            "currentSha256": version1.sha256,
            "currentExecutionId": A.EXEC_2026_12,
            "reason": "fictional amount change",
            "authorizedAt": "2026-12-29T10:00:00Z",
        }
        correction = {
            "currentVersion": 1,
            "currentSha256": version1.sha256,
            "authorization": authorization,
        }
        with self.assertRaises(EfsError) as caught:
            store.publish(
                draft2,
                confirmation2,
                result=second,
                review=first.bundle.review,
                confirmation_evidence=evidence2,
                correction=correction,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CORRECTION)

        adjustment = {
            "kind": "adjustment",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "businessId": second.execution_record.business_id,
            "previousExecutionId": A.EXEC_2026_12,
            "newExecutionId": new_execution,
            "previousPostingRef": old_confirmation["postingRef"],
            "newPostingRef": reference,
            "authorizedAt": "2026-12-29T10:05:00Z",
        }
        adjustment_id = "adjust-2026-12"
        authorization2 = copy.deepcopy(authorization)
        authorization2["adjustmentRef"] = {
            "id": adjustment_id,
            "sha256": sha256_hex(adjustment),
        }
        evidence3 = dict(evidence2)
        evidence3[adjustment_id] = adjustment
        version2 = store.publish(
            draft2,
            confirmation2,
            result=second,
            review=first.bundle.review,
            confirmation_evidence=evidence3,
            correction={
                "currentVersion": 1,
                "currentSha256": version1.sha256,
                "authorization": authorization2,
            },
        )
        self.assertEqual(version2.version, 2)
        self.assertEqual(version2.raw["supersedes"], version1.sha256)


if __name__ == "__main__":
    unittest.main()

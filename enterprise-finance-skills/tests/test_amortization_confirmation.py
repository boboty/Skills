"""EFS-03 external confirmation, posted safety and versioned correction."""

import copy
import os
import shutil
import tempfile
import unittest

from tests import test_amortization_support as A

import amortization_cli as entry
import month_end_result as mer
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.errors import EfsError
from efs_core.jsonstrict import load_bytes

PERIOD = "2026-12"
EXEC_2 = "66666666-6666-4666-8666-666666666666"
NEW_EXECUTION = "88888888-8888-4888-8888-888888888888"


def _first(root, period=PERIOD, status="unposted", ledger=None, opening_period=None):
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period, status=status, ledger=ledger, opening_period=opening_period
    )
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    A.seed_opening(store_dir, materials, opening_period=opening_period)
    assembled = A.run_month(
        directory, store_dir, os.path.join(root, "out"), A.EXEC_2026_12, A.start_of(period)
    )[0]
    store = A.make_store(store_dir, materials["amortization-ledger.json"])
    return store_dir, store, materials, assembled, directory


def _publish(store, assembled):
    confirmation, evidence = A.posted_confirmation(assembled, assembled.snapshot_draft)
    return store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=assembled.result,
        review=assembled.bundle.review,
        confirmation_evidence=evidence,
    )


class ConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs03-confirm-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_posted_confirmation_is_atomic_and_complete(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        version = _publish(store, first)
        self.assertEqual(version.version, 1)
        self.assertEqual(version.period_id, PERIOD)
        with open(
            os.path.join(store.period_dir(PERIOD), "v000001.confirmation.json"),
            "rb",
        ) as handle:
            stored = load_bytes(handle.read())
        self.assertEqual(stored["financialStatus"], "posted")
        self.assertIn("posting", stored)
        self.assertEqual(store.verify_chain(PERIOD).period_id, PERIOD)

    def test_not_required_with_candidates_blocks(self):
        _store_dir, store, _materials, first, _directory = _first(self.root, status="notRequired")
        self.assertTrue(first.result.candidate_vouchers)
        confirmation = A.not_required_confirmation(first, first.snapshot_draft)
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)

    def test_not_required_without_candidates_is_accepted(self):
        ledger = A.ledger_obj(originalAmount="1000.00", residualValue="100.00", termMonths=7)
        _store_dir, store, _materials, first, _directory = _first(
            self.root, period="2026-09", status="notRequired", ledger=ledger, opening_period="2026-08"
        )
        self.assertEqual(first.result.candidate_vouchers, ())
        confirmation = A.not_required_confirmation(first, first.snapshot_draft)
        version = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
        )
        self.assertEqual(version.period_id, "2026-09")
        self.assertEqual(version.version, 1)

    def test_posted_without_projection_blocks(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation = A.make_confirmation(
            first,
            first.snapshot_draft,
            "posted",
            posting_ref={"id": "posting-x", "sha256": "a" * 64},
        )
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)

    def test_wrong_posting_projection_blocks(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        posting = copy.deepcopy(confirmation["posting"])
        posting["entries"][0]["amount"] = "1.00"
        reference = {"id": confirmation["postingRef"]["id"], "sha256": sha256_hex(posting)}
        confirmation["postingRef"] = reference
        confirmation["posting"] = posting
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence={reference["id"]: posting},
            )
        self.assertEqual(caught.exception.code, E.E_POSTING_MISMATCH)

    def test_unresolved_matter_blocks(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["unresolvedMatters"] = [{"code": "OPEN"}]
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)

    def test_content_digest_mismatch_writes_nothing(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["contentSha256"] = "0" * 64
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)
        self.assertIsNone(store.effective(PERIOD))

    def test_result_digest_mismatch_writes_nothing(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["resultSha256"] = "0" * 64
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)
        self.assertIsNone(store.effective(PERIOD))

    def test_unposted_confirmation_is_not_accepted(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["financialStatus"] = "unposted"
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, E.E_VALUE_ENUM)

    def test_republish_is_idempotent(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        version1 = _publish(store, first)
        version2 = _publish(store, first)
        self.assertEqual(version1.sha256, version2.sha256)
        self.assertEqual(version2.version, 1)

    def test_interrupted_temp_file_is_not_state(self):
        _store_dir, store, _materials, _first_result, _directory = _first(self.root)
        directory = store.period_dir(PERIOD)
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, ".v000001.json.tmp.1"), "w", encoding="utf-8") as handle:
            handle.write("partial")
        self.assertIsNone(store.effective(PERIOD))

    def test_correction_supersedes_and_keeps_old_files(self):
        store_dir, store, materials, first, directory = _first(self.root)
        version1 = _publish(store, first)
        second = A.run_month(
            directory,
            store_dir,
            os.path.join(self.root, "out2"),
            EXEC_2,
            A.start_of(PERIOD),
        )[0]
        confirmation2, evidence2 = A.posted_confirmation(second, second.snapshot_draft)
        authorization = {
            "schemaVersion": "efs/snapshot-correction/v1",
            "kind": "correction",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "currency": A.CURRENCY,
            "module": A.MODULE,
            "objectId": A.OBJECT_ID,
            "periodId": PERIOD,
            "currentVersion": 1,
            "currentSha256": version1.sha256,
            "currentExecutionId": A.EXEC_2026_12,
            "reason": "fictional correction",
            "authorizedAt": "2026-12-29T10:00:00Z",
        }
        version2 = store.publish(
            second.snapshot_draft,
            confirmation2,
            result=second.result,
            review=second.bundle.review,
            confirmation_evidence=evidence2,
            correction={
                "currentVersion": 1,
                "currentSha256": version1.sha256,
                "authorization": authorization,
            },
        )
        self.assertEqual(version2.version, 2)
        self.assertEqual(version2.raw["supersedes"], version1.sha256)
        self.assertTrue(
            os.path.isfile(os.path.join(store.period_dir(PERIOD), "v000001.json"))
        )
        self.assertEqual(store.read_effective(PERIOD).sha256, version2.sha256)
        self.assertEqual(store.verify_chain(PERIOD).period_id, PERIOD)

    def test_correction_requires_an_explicit_authorization(self):
        store_dir, store, _materials, first, directory = _first(self.root)
        _publish(store, first)
        second = A.run_month(
            directory,
            store_dir,
            os.path.join(self.root, "out2"),
            EXEC_2,
            A.start_of(PERIOD),
        )[0]
        confirmation2, evidence2 = A.posted_confirmation(second, second.snapshot_draft)
        with self.assertRaises(EfsError) as caught:
            store.publish(
                second.snapshot_draft,
                confirmation2,
                result=second.result,
                review=second.bundle.review,
                confirmation_evidence=evidence2,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CONFLICT)
        authorization = {
            "schemaVersion": "efs/snapshot-correction/v1",
            "kind": "correction",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "currency": A.CURRENCY,
            "module": A.MODULE,
            "objectId": A.OBJECT_ID,
            "periodId": PERIOD,
            "currentVersion": 9,
            "currentSha256": "d" * 64,
            "currentExecutionId": A.EXEC_2026_12,
            "reason": "stale",
            "authorizedAt": "2026-12-29T10:00:00Z",
        }
        with self.assertRaises(EfsError) as caught:
            store.publish(
                second.snapshot_draft,
                confirmation2,
                result=second.result,
                review=second.bundle.review,
                confirmation_evidence=evidence2,
                correction={
                    "currentVersion": 9,
                    "currentSha256": "d" * 64,
                    "authorization": authorization,
                },
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CORRECTION)

    def test_posted_amount_change_requires_an_explicit_adjustment(self):
        _store_dir, store, _materials, first, _directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        version1 = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        with open(
            os.path.join(store.period_dir(PERIOD), "v000001.confirmation.json"),
            "rb",
        ) as handle:
            old_confirmation = snap.parse_confirmation(
                load_bytes(handle.read()), "/confirmation", require_posting=True
            )

        raw = copy.deepcopy(first.result.to_dict())
        raw["executionRecord"]["executionId"] = NEW_EXECUTION
        for detail in raw["details"]:
            detail["rawAmount"] = "1800.00"
            detail["amount"] = "1800.00"
            detail["roundingDelta"] = "0"
        for voucher in raw["candidateVouchers"]:
            voucher["executionId"] = NEW_EXECUTION
            voucher["voucherId"] = NEW_EXECUTION + "/" + voucher["slot"]
            for item in voucher["entries"]:
                item["amount"] = "1800.00"
        raw["executionRecord"]["outputSha256"] = mer.output_sha256(
            raw["details"], raw["candidateVouchers"], raw["issues"]
        )
        second = mer.parse_month_end_result(raw)
        posting = A.posting_object(second, period_id=PERIOD)
        reference = {"id": "posting-" + PERIOD, "sha256": sha256_hex(posting)}
        confirmation2 = copy.deepcopy(confirmation)
        confirmation2["postingRef"] = reference
        confirmation2["posting"] = posting
        confirmation2["resultSha256"] = sha256_hex(second.to_dict())
        draft2 = copy.deepcopy(first.snapshot_draft)
        draft2["executionId"] = NEW_EXECUTION
        evidence2 = {reference["id"]: posting}
        authorization = {
            "schemaVersion": "efs/snapshot-correction/v1",
            "kind": "correction",
            "companyId": A.COMPANY_ID,
            "ledgerId": A.LEDGER_ID,
            "currency": A.CURRENCY,
            "module": A.MODULE,
            "objectId": A.OBJECT_ID,
            "periodId": PERIOD,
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
            "newExecutionId": NEW_EXECUTION,
            "previousPostingRef": old_confirmation["postingRef"],
            "newPostingRef": reference,
            "authorizedAt": "2026-12-29T10:05:00Z",
        }
        adjustment_id = "adjust-" + PERIOD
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

    def test_shell_publish_posted_end_to_end(self):
        store_dir, store, _materials, first, directory = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation_path = os.path.join(self.root, "confirmation.json")
        evidence_path = os.path.join(self.root, "evidence.json")
        with open(confirmation_path, "wb") as handle:
            handle.write(canonical_bytes(confirmation))
        with open(evidence_path, "wb") as handle:
            handle.write(canonical_bytes(evidence))
        args = type("Args", (), {})()
        args.materials = directory
        args.store = store_dir
        args.confirmation = confirmation_path
        args.confirmation_evidence = evidence_path
        args.result = os.path.join(self.root, "out", "month-end-result.json")
        args.out = None
        args.correction_authorization = None
        args.correct_current_version = None
        args.correct_current_sha256 = None
        args.execution_id = None
        args.started_at = None
        args.opening = None
        args.opening_confirmation = None
        self.assertEqual(entry._shell_publish(args), 0)
        self.assertEqual(store.verify_chain(PERIOD).period_id, PERIOD)


if __name__ == "__main__":
    unittest.main()

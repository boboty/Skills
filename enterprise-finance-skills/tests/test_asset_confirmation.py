"""EFS-02 explicit confirmation, posted projection, atomic publish and versions."""

import copy
import os
import shutil
import tempfile
import unittest

from tests import asset_support as A

import enterprise_month_end as entry
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core.canonical import sha256_hex
from efs_core.errors import EfsError
from efs_core.jsonstrict import load_bytes

PERIOD = "2026-12"
OPENING = "2026-11"


def _first(root, period=PERIOD, status="unposted", ledger=None, policy=None, execution_id=None):
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(period, ledger=ledger, policy=policy, status=status)
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    A.seed_opening(store_dir, materials)
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory,
        store_dir,
        os.path.join(root, "out"),
        execution_id or A.EXEC_2026_12,
        A.start_of(period),
    )
    store = A.make_store(store_dir, materials["asset-ledger.json"])
    return store_dir, store, materials, assembled


def _files(store, period=PERIOD):
    directory = store.period_dir(period)
    if not os.path.isdir(directory):
        return []
    return sorted(name for name in os.listdir(directory) if name.endswith(".json"))


def _publish(store, assembled, posting=None, mutate=None):
    confirmation, evidence = A.posted_confirmation(assembled, assembled.snapshot_draft)
    if mutate is not None:
        reference = confirmation["postingRef"]
        mutate(evidence[reference["id"]], confirmation)
        confirmation["postingRef"] = {
            "id": reference["id"],
            "sha256": sha256_hex(evidence[reference["id"]]),
        }
        confirmation["posting"] = evidence[reference["id"]]
    return store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=assembled.result,
        review=assembled.bundle.review,
        confirmation_evidence=evidence,
    )


class ConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-confirm-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_posted_publish_is_atomic_and_complete(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        published = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        self.assertEqual(published.version, 1)
        files = _files(store)
        self.assertIn("v000001.json", files)
        self.assertIn("v000001.confirmation.json", files)
        self.assertFalse(
            any(name.startswith(".") or ".tmp." in name for name in os.listdir(store.period_dir(PERIOD)))
        )
        effective = store.read_effective(PERIOD)
        self.assertEqual(effective.raw["content"], first.snapshot_draft["content"])
        with open(
            os.path.join(store.period_dir(PERIOD), "v000001.confirmation.json"), "rb"
        ) as handle:
            stored_confirmation = load_bytes(handle.read())
        self.assertIn("posting", stored_confirmation)
        self.assertEqual(
            stored_confirmation["posting"]["entries"],
            confirmation["posting"]["entries"],
        )
        self.assertEqual(
            effective.raw["previousSha256"], store.read_effective(OPENING).sha256
        )

    def test_not_required_with_candidates_blocks(self):
        _store_dir, store, _materials, first = _first(self.root)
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
        self.assertIsNone(store.read_effective(PERIOD))

    def test_not_required_without_candidates_is_accepted(self):
        _store_dir, store, _materials, first = _first(
            self.root,
            period="2026-04",
            status="notRequired",
            ledger=A.ledger_obj(usefulLifeMonths=2),
            execution_id=A.EXEC_2027_01,
        )
        self.assertEqual(first.result.candidate_vouchers, ())
        confirmation = A.not_required_confirmation(first, first.snapshot_draft)
        published = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
        )
        self.assertEqual(published.version, 1)

    def test_posted_without_projection_blocks(self):
        _store_dir, store, _materials, first = _first(self.root)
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
        self.assertIsNone(store.read_effective(PERIOD))

    def test_wrong_posting_projection_blocks(self):
        def amount(posting, confirmation):
            posting["entries"][0]["amount"] = "1.00"

        def account(posting, confirmation):
            posting["entries"][0]["accountCode"] = "1999"

        def side(posting, confirmation):
            posting["entries"][0]["side"] = (
                "credit" if posting["entries"][0]["side"] == "debit" else "debit"
            )

        def slot(posting, confirmation):
            posting["entries"][0]["slot"] = "other"

        for mutate in (amount, account, side, slot):
            with self.subTest(mutate=mutate.__name__):
                _store_dir, store, _materials, first = _first(
                    tempfile.mkdtemp(prefix="efs02-wrong-", dir=self.root)
                )
                with self.assertRaises(EfsError) as caught:
                    _publish(store, first, mutate=mutate)
                self.assertIn(
                    caught.exception.code,
                    (E.E_POSTING_MISMATCH, snap.E_SNAPSHOT_CHAIN),
                )
                self.assertIsNone(store.read_effective(PERIOD))

    def test_posting_identity_mismatch_blocks(self):
        def execution(posting, confirmation):
            posting["executionId"] = "99999999-9999-4999-8999-999999999999"

        def period(posting, confirmation):
            posting["periodId"] = "2027-01"

        def currency(posting, confirmation):
            posting["currency"] = "USD"

        def business(posting, confirmation):
            posting["businessId"] = "f" * 64

        for mutate in (execution, period, currency, business):
            with self.subTest(mutate=mutate.__name__):
                _store_dir, store, _materials, first = _first(
                    tempfile.mkdtemp(prefix="efs02-ident-", dir=self.root)
                )
                with self.assertRaises(EfsError) as caught:
                    _publish(store, first, mutate=mutate)
                self.assertIn(
                    caught.exception.code,
                    (E.E_POSTING_MISMATCH, snap.E_SNAPSHOT_CHAIN),
                )

    def test_posted_at_outside_window_blocks(self):
        def before(posting, confirmation):
            posting["postedAt"] = "2026-12-01T00:00:00Z"

        def after(posting, confirmation):
            posting["postedAt"] = "2026-12-31T10:00:02Z"

        for mutate in (before, after):
            with self.subTest(mutate=mutate.__name__):
                _store_dir, store, _materials, first = _first(
                    tempfile.mkdtemp(prefix="efs02-window-", dir=self.root)
                )
                with self.assertRaises(EfsError) as caught:
                    _publish(store, first, mutate=mutate)
                self.assertEqual(caught.exception.code, E.E_EVIDENCE_EXPIRED)

    def test_unresolved_matter_blocks(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["unresolvedMatters"] = ["open adjustment"]
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)
        self.assertIsNone(store.read_effective(PERIOD))

    def test_confirmation_identity_must_match(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["ledgerId"] = "ledger-999"
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)
        self.assertIsNone(store.read_effective(PERIOD))

    def test_confirmation_kind_must_be_period_close(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["kind"] = snap.CONFIRM_OPENING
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
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["contentSha256"] = "b" * 64
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)
        self.assertEqual(_files(store), [])

    def test_result_digest_mismatch_writes_nothing(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation["resultSha256"] = "c" * 64
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)

    def test_unposted_confirmation_is_not_accepted(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation = A.make_confirmation(first, first.snapshot_draft, "unposted")
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
            )
        self.assertEqual(caught.exception.code, E.E_VALUE_ENUM)

    def test_publish_without_prior_blocks(self):
        _store_dir, store, _materials, first = _first(self.root)
        shutil.rmtree(store.period_dir(OPENING))
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_MISSING)

    def test_republish_is_idempotent(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        first_publish = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        second_publish = store.publish(
            copy.deepcopy(first.snapshot_draft),
            copy.deepcopy(confirmation),
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=copy.deepcopy(evidence),
        )
        self.assertEqual(first_publish.sha256, second_publish.sha256)
        self.assertEqual(second_publish.version, 1)

    def test_publish_lock_blocks_a_second_publisher(self):
        _store_dir, store, _materials, first = _first(self.root)
        directory = store.period_dir(PERIOD)
        os.makedirs(directory, exist_ok=True)
        lock = os.path.join(directory, ".publish.lock")
        with open(lock, "w", encoding="utf-8") as handle:
            handle.write("busy")
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        with self.assertRaises(EfsError) as caught:
            store.publish(
                first.snapshot_draft,
                confirmation,
                result=first.result,
                review=first.bundle.review,
                confirmation_evidence=evidence,
            )
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_BUSY)
        self.assertTrue(os.path.isfile(lock))

    def test_correction_supersedes_and_keeps_old_files(self):
        _store_dir, store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        version1 = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        second = A.run_month(
            os.path.join(self.root, "materials"),
            _store_dir,
            os.path.join(self.root, "out2"),
            A.EXEC_2027_01,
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
            "objectId": A.ASSET_ID,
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
        self.assertNotEqual(version2.sha256, version1.sha256)
        self.assertEqual(version2.raw["supersedes"], version1.sha256)
        self.assertTrue(
            os.path.isfile(
                os.path.join(store.period_dir(PERIOD), "v000001.json")
            )
        )
        self.assertEqual(store.read_effective(PERIOD).sha256, version2.sha256)
        self.assertEqual(store.verify_chain(PERIOD).period_id, PERIOD)

    def test_correction_requires_an_explicit_authorization(self):
        _store_dir, store, _materials, first = _first(self.root)
        _publish(store, first)
        second = A.run_month(
            os.path.join(self.root, "materials"),
            _store_dir,
            os.path.join(self.root, "out2"),
            A.EXEC_2027_01,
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
            "objectId": A.ASSET_ID,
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

    def test_interrupted_temp_file_is_not_state(self):
        _store_dir, store, _materials, _first_result = _first(self.root)
        directory = store.period_dir(PERIOD)
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, ".v000001.json.tmp.1"), "w", encoding="utf-8") as handle:
            handle.write("{}")
        self.assertIsNone(store.effective(PERIOD))


class ConfirmationCliTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-confirm-cli-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_shell_publish_posted_end_to_end(self):
        store_dir, _store, _materials, first = _first(self.root)
        confirmation, evidence = A.posted_confirmation(first, first.snapshot_draft)
        confirmation_path = os.path.join(self.root, "confirmation.json")
        evidence_path = os.path.join(self.root, "evidence.json")
        from efs_core.canonical import canonical_bytes

        with open(confirmation_path, "wb") as handle:
            handle.write(canonical_bytes(confirmation))
            handle.write(b"\n")
        with open(evidence_path, "wb") as handle:
            handle.write(canonical_bytes(evidence))
            handle.write(b"\n")
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            code = entry.main(
                [
                    "publish",
                    "--materials",
                    os.path.join(self.root, "materials"),
                    "--store",
                    store_dir,
                    "--confirmation",
                    confirmation_path,
                    "--confirmation-evidence",
                    evidence_path,
                    "--result",
                    os.path.join(self.root, "out", "month-end-result.json"),
                ]
            )
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()

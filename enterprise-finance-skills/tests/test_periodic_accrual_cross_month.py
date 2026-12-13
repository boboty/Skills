"""EFS-05 cross-month inheritance, expiry, skips, broken chains and repeats."""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from argparse import Namespace

from tests import test_periodic_accrual_support as P

import month_end_snapshot as snap
import periodic_accrual as entry
import periodic_accrual_engine as engine

from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.errors import EfsError


def _case(root, period_id, item=None, opening_period=None):
    materials = P.build_materials(period_id, item=item, opening_period=opening_period)
    directory = os.path.join(root, "materials-" + period_id)
    P.write_materials(directory, materials)
    return materials, directory


def _run(directory, store_dir, root, period_id, execution_id):
    return P.run_month(
        directory,
        store_dir,
        os.path.join(root, "out-" + execution_id),
        execution_id,
        P.start_of(period_id),
    )


def _publish(assembled, store):
    if assembled.result.candidate_vouchers:
        confirmation, evidence = P.posted_confirmation(assembled, assembled.snapshot_draft)
        return store.publish(
            assembled.snapshot_draft,
            confirmation,
            result=assembled.result,
            review=assembled.bundle.review,
            confirmation_evidence=evidence,
        )
    confirmation = P.not_required_confirmation(assembled, assembled.snapshot_draft)
    return store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=assembled.result,
        review=assembled.bundle.review,
    )


def _snapshot(period_id, previous_sha, execution_id, content=None):
    return {
        "schemaVersion": snap.SNAPSHOT_VERSION,
        "companyId": P.COMPANY_ID,
        "ledgerId": P.LEDGER_ID,
        "currency": P.CURRENCY,
        "module": P.MODULE,
        "objectId": P.ITEM_ID,
        "periodId": period_id,
        "version": 1,
        "kind": snap.KIND_MONTH,
        "status": snap.STATUS_CONFIRMED,
        "moduleVersion": engine.MODULE_VERSION,
        "executionId": execution_id,
        "previousSha256": previous_sha,
        "supersedes": None,
        "basisRef": {"id": "basis-x", "sha256": "a" * 64},
        "content": content if content is not None else {"marker": "x"},
    }


def _write_snapshot(store, period_id, raw, version=1):
    raw = dict(raw)
    raw["version"] = version
    content = raw["content"]
    confirmation = {
        "schemaVersion": snap.CONFIRMATION_VERSION,
        "id": "confirm-%s-v%d" % (period_id, version),
        "kind": snap.CONFIRM_CLOSE,
        "companyId": P.COMPANY_ID,
        "ledgerId": P.LEDGER_ID,
        "currency": P.CURRENCY,
        "module": P.MODULE,
        "objectId": P.ITEM_ID,
        "periodId": period_id,
        "contentSha256": sha256_hex(content),
        "resultSha256": "0" * 64,
        "financialStatus": "notRequired",
        "reason": "fictional",
        "unresolvedMatters": [],
        "confirmedAt": period_id + "-28T12:00:00Z",
    }
    raw["basisRef"] = {"id": confirmation["id"], "sha256": sha256_hex(confirmation)}
    directory = store.period_dir(period_id)
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "v%06d.json" % version), "wb") as handle:
        handle.write(canonical_bytes(raw))
        handle.write(b"\n")
    with open(
        os.path.join(directory, "v%06d.confirmation.json" % version), "wb"
    ) as handle:
        handle.write(canonical_bytes(confirmation))
        handle.write(b"\n")


class CrossMonthTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs05-cross-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_two_months_across_year_continue(self):
        item = P.item_obj(startPeriod="2026-11", endPeriod="2027-02")
        materials, directory = _case(self.root, "2026-11", item=item, opening_period="2026-10")
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials, "2026-10")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-11", P.EXEC_2026_11)
        self.assertEqual(first.holder["outcome"].cumulative_text, "1200.00")
        snap1 = _publish(first, store)

        _m2, dir2 = _case(self.root, "2026-12", item=item, opening_period="2026-11")
        second, store2, *_ = _run(dir2, store_dir, self.root, "2026-12", P.EXEC_2026_12)
        evidence = {
            item["role"]: item["sha256"]
            for item in second.result.execution_record.evidence
        }
        self.assertIn("previous", evidence)
        self.assertEqual(evidence["previous"], snap1.sha256)
        self.assertEqual(second.holder["outcome"].cumulative_text, "2400.00")
        _publish(second, store2)

        _m3, dir3 = _case(self.root, "2027-01", item=item, opening_period="2026-12")
        third, store3, *_ = _run(dir3, store_dir, self.root, "2027-01", P.EXEC_2027_01)
        self.assertEqual(third.holder["outcome"].cumulative_text, "3600.00")
        self.assertEqual(third.holder["outcome"].occurrences_done, 3)
        self.assertEqual(third.result.execution_record.decision, "new")
        snap3 = _publish(third, store3)
        self.assertEqual(snap3.period_id, "2027-01")
        self.assertEqual(store3.verify_chain("2027-01").period_id, "2027-01")

    def test_expired_months_continue_the_chain_without_accrual(self):
        item = P.item_obj(endPeriod="2026-02")
        materials, directory = _case(self.root, "2026-01", item=item, opening_period="2025-12")
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials, "2025-12")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)
        _m2, dir2 = _case(self.root, "2026-02", item=item, opening_period="2026-01")
        second, store2, *_ = _run(dir2, store_dir, self.root, "2026-02", P.EXEC_2026_02)
        _publish(second, store2)

        _m3, dir3 = _case(self.root, "2026-03", item=item, opening_period="2026-02")
        third, store3, *_ = _run(dir3, store_dir, self.root, "2026-03", P.EXEC_2026_03)
        self.assertEqual(third.holder["outcome"].status, engine.STATUS_EXPIRED)
        self.assertEqual(third.holder["outcome"].cumulative_text, "2400.00")
        snap3 = _publish(third, store3)
        self.assertEqual(snap3.period_id, "2026-03")

        _m4, dir4 = _case(self.root, "2026-04", item=item, opening_period="2026-03")
        fourth, store4, *_ = _run(dir4, store_dir, self.root, "2026-04", P.EXEC_2026_11)
        self.assertEqual(fourth.holder["outcome"].status, engine.STATUS_EXPIRED)
        self.assertEqual(fourth.holder["outcome"].occurrences_done, 2)
        self.assertEqual(fourth.result.candidate_vouchers, ())
        _publish(fourth, store4)
        self.assertEqual(store4.verify_chain("2026-04").period_id, "2026-04")

    def test_changed_item_term_blocks_continuity(self):
        materials, directory = _case(self.root, "2026-01", opening_period="2025-12")
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials, "2025-12")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)

        changed = P.item_obj(amountPerOccurrence="1300.00")
        _m2, dir2 = _case(self.root, "2026-02", item=changed, opening_period="2026-01")
        second, *_ = _run(dir2, store_dir, self.root, "2026-02", P.EXEC_2026_02)
        self.assertEqual(second.result.execution_record.status, "blocked")
        self.assertEqual(second.result.candidate_vouchers, ())
        self.assertIn(
            engine.E_PERIODIC_PRIOR_MISMATCH,
            [issue.code for issue in second.result.issues],
        )

    def test_skip_month_is_rejected(self):
        materials, _directory = _case(self.root, "2027-02", opening_period="2026-11")
        store_dir = os.path.join(self.root, "store")
        store = P.make_store(store_dir, materials["periodic-accrual-item.json"])
        P.seed_opening(store_dir, materials, "2026-11")
        opening = store.read_effective("2026-11")
        _write_snapshot(
            store,
            "2027-01",
            _snapshot("2027-01", opening.sha256, P.EXEC_2027_01),
        )
        with self.assertRaises(EfsError) as caught:
            store.read_prior("2027-02")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_SKIP)

    def test_broken_chain_is_rejected(self):
        materials, _directory = _case(self.root, "2027-01", opening_period="2026-11")
        store_dir = os.path.join(self.root, "store")
        store = P.make_store(store_dir, materials["periodic-accrual-item.json"])
        P.seed_opening(store_dir, materials, "2026-11")
        _write_snapshot(
            store, "2026-12", _snapshot("2026-12", "0" * 64, P.EXEC_2026_12)
        )
        with self.assertRaises(EfsError) as caught:
            store.read_prior("2027-01")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)

    def test_ambiguous_versions_are_rejected(self):
        materials, _directory = _case(self.root, "2026-12", opening_period="2026-11")
        store_dir = os.path.join(self.root, "store")
        store = P.make_store(store_dir, materials["periodic-accrual-item.json"])
        P.seed_opening(store_dir, materials, "2026-11")
        opening = store.read_effective("2026-11")
        _write_snapshot(
            store,
            "2026-12",
            _snapshot("2026-12", opening.sha256, P.EXEC_2026_12, {"marker": "a"}),
            version=1,
        )
        _write_snapshot(
            store,
            "2026-12",
            _snapshot("2026-12", opening.sha256, P.EXEC_2027_01, {"marker": "b"}),
            version=2,
        )
        with self.assertRaises(EfsError) as caught:
            store.effective("2026-12")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_AMBIGUOUS)

    def test_snapshot_without_confirmation_is_not_state(self):
        materials, _directory = _case(self.root, "2026-12", opening_period="2026-11")
        store_dir = os.path.join(self.root, "store")
        store = P.make_store(store_dir, materials["periodic-accrual-item.json"])
        P.seed_opening(store_dir, materials, "2026-11")
        opening = store.read_effective("2026-11")
        raw = _snapshot("2026-12", opening.sha256, P.EXEC_2026_12)
        directory = store.period_dir("2026-12")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "v000001.json"), "wb") as handle:
            handle.write(canonical_bytes(raw))
            handle.write(b"\n")
        with self.assertRaises(EfsError) as caught:
            store.effective("2026-12")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)

    def test_repeat_publish_is_idempotent(self):
        materials, directory = _case(self.root, "2026-01", opening_period="2025-12")
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials, "2025-12")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        confirmation, evidence = P.posted_confirmation(first, first.snapshot_draft)
        published = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        again = store.publish(
            first.snapshot_draft,
            confirmation,
            result=first.result,
            review=first.bundle.review,
            confirmation_evidence=evidence,
        )
        self.assertEqual(again.sha256, published.sha256)
        self.assertEqual(again.version, 1)

    def test_published_month_requires_explicit_history(self):
        materials, directory = _case(self.root, "2026-01", opening_period="2025-12")
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials, "2025-12")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)
        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=P.EXEC_RERUN,
            started_at=P.start_of("2026-01"),
            out=os.path.join(self.root, "again"),
        )
        with self.assertRaises(EfsError) as caught:
            entry._shell_run(args)
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_ALREADY_PUBLISHED)

        source = P.module_source(
            materials["periodic-accrual-item.json"],
            materials["periodic-accrual-policy.json"],
            "2026-01",
        )
        opening = store.read_effective("2025-12")
        rerun = P.rerun_materials(
            materials, first.result, source, prior_raw=opening.raw, status="unposted"
        )
        rerun_dir = os.path.join(self.root, "rerun")
        P.write_materials(rerun_dir, rerun)
        args = Namespace(
            materials=rerun_dir,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=P.EXEC_RERUN,
            started_at=P.start_of("2026-01"),
            out=os.path.join(self.root, "out-history"),
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(entry._shell_run(args), 0)
        with open(
            os.path.join(self.root, "out-history", "summary.txt"), "r", encoding="utf-8"
        ) as handle:
            summary = handle.read()
        self.assertIn("decision=duplicate", summary)
        self.assertIn("snapshotDraft=no", summary)


if __name__ == "__main__":
    unittest.main()

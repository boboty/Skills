"""EFS-02 cross-month inheritance, skips, broken chains and repeat runs."""

import os
import shutil
import tempfile
import unittest
from argparse import Namespace
import contextlib
import io

from tests import asset_support as A

import enterprise_month_end as entry
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core.canonical import canonical_bytes
from efs_core.canonical import sha256_hex
from efs_core.errors import EfsError

EXEC_RERUN = "55555555-5555-4555-8555-555555555555"


def _case(root, period_id, status="notRequired", ledger=None, policy=None, opening_period=None):
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period_id,
        ledger=ledger,
        policy=policy,
        opening_period=opening_period,
        status=status,
    )
    directory = os.path.join(root, "materials-" + period_id)
    A.write_materials(directory, materials)
    return store_dir, materials, directory


def _run(directory, store_dir, root, period_id, execution_id):
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory,
        store_dir,
        os.path.join(root, "out-" + execution_id),
        execution_id,
        A.start_of(period_id),
    )
    return assembled


def _publish(assembled, store):
    confirmation, evidence = A.posted_confirmation(
        assembled, assembled.snapshot_draft
    )
    return store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=assembled.result,
        review=assembled.bundle.review,
        confirmation_evidence=evidence,
    )


def _snapshot(store, period_id, previous_sha, execution_id, content=None):
    return {
        "schemaVersion": snap.SNAPSHOT_VERSION,
        "companyId": A.COMPANY_ID,
        "ledgerId": A.LEDGER_ID,
        "currency": A.CURRENCY,
        "module": A.MODULE,
        "objectId": A.ASSET_ID,
        "periodId": period_id,
        "version": 1,
        "kind": snap.KIND_MONTH,
        "status": snap.STATUS_CONFIRMED,
        "moduleVersion": "1.0.0",
        "executionId": execution_id,
        "previousSha256": previous_sha,
        "supersedes": None,
        "basisRef": {"id": "basis-x", "sha256": "a" * 64},
        "content": content if content is not None else {"assetId": A.ASSET_ID},
    }


def _write_snapshot(store, period_id, raw, version=1):
    raw = dict(raw)
    raw["version"] = version
    content = raw["content"]
    confirmation = {
        "schemaVersion": snap.CONFIRMATION_VERSION,
        "id": "confirm-%s-v%d" % (period_id, version),
        "kind": snap.CONFIRM_CLOSE,
        "companyId": A.COMPANY_ID,
        "ledgerId": A.LEDGER_ID,
        "currency": A.CURRENCY,
        "module": A.MODULE,
        "objectId": A.ASSET_ID,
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
    path = os.path.join(directory, "v%06d.json" % version)
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(raw))
        handle.write(b"\n")
    with open(
        os.path.join(directory, "v%06d.confirmation.json" % version), "wb"
    ) as handle:
        handle.write(canonical_bytes(confirmation))
        handle.write(b"\n")


def _raw_opening(store):
    return store.read_effective(snap.previous_period("2026-12")).raw


class CrossMonthTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-cross-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_two_consecutive_months_cross_year(self):
        store_dir, materials, directory = _case(self.root, "2026-12")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials)
        first = _run(directory, store_dir, self.root, "2026-12", A.EXEC_2026_12)
        snap1 = _publish(first, store)
        self.assertEqual(first.holder["outcome"].cumulative_text, "20900.00")

        store_dir2, materials2, directory2 = _case(self.root, "2027-01")
        second = _run(directory2, store_dir, self.root, "2027-01", A.EXEC_2027_01)
        evidence = {item["role"]: item["sha256"] for item in second.result.execution_record.evidence}
        self.assertIn("previous", evidence)
        self.assertEqual(evidence["previous"], snap1.sha256)
        self.assertEqual(second.holder["outcome"].cumulative_text, "22800.00")
        snap2 = _publish(second, store)
        self.assertEqual(snap2.period_id, "2027-01")
        self.assertEqual(snap2.version, 1)
        self.assertEqual(store.verify_chain("2027-01").period_id, "2027-01")

    def test_skip_month_is_rejected(self):
        store_dir, materials, _directory = _case(self.root, "2027-02")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        # Seed the opening two months back and then falsely write 2027-01 while
        # skipping 2026-12; the chain check must refuse the gap.
        A.seed_opening(store_dir, materials, opening_period="2026-11")
        opening = store.read_effective("2026-11")
        _write_snapshot(
            store,
            "2027-01",
            _snapshot(store, "2027-01", opening.sha256, A.EXEC_2027_01),
        )
        with self.assertRaises(EfsError) as caught:
            store.read_prior("2027-02")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_SKIP)

    def test_broken_chain_is_rejected(self):
        store_dir, materials, _directory = _case(self.root, "2027-01")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials, opening_period="2026-11")
        _write_snapshot(
            store,
            "2026-12",
            _snapshot(store, "2026-12", "0" * 64, A.EXEC_2026_12),
        )
        with self.assertRaises(EfsError) as caught:
            store.read_prior("2027-01")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_CHAIN)

    def test_ambiguous_versions_are_rejected(self):
        store_dir, materials, _directory = _case(self.root, "2026-12")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials)
        opening = store.read_effective("2026-11")
        _write_snapshot(
            store,
            "2026-12",
            _snapshot(store, "2026-12", opening.sha256, A.EXEC_2026_12, {"marker": "a"}),
            version=1,
        )
        _write_snapshot(
            store,
            "2026-12",
            _snapshot(store, "2026-12", opening.sha256, A.EXEC_2027_01, {"marker": "b"}),
            version=2,
        )
        with self.assertRaises(EfsError) as caught:
            store.effective("2026-12")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_AMBIGUOUS)

    def test_snapshot_without_confirmation_is_not_state(self):
        store_dir, materials, _directory = _case(self.root, "2026-12")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials)
        opening = store.read_effective("2026-11")
        raw = _snapshot(
            store, "2026-12", opening.sha256, A.EXEC_2026_12, {"marker": "a"}
        )
        directory = store.period_dir("2026-12")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "v000001.json"), "wb") as handle:
            handle.write(canonical_bytes(raw))
            handle.write(b"\n")
        with self.assertRaises(EfsError) as caught:
            store.effective("2026-12")
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_UNCONFIRMED)

    def test_same_month_rerun_does_not_accumulate(self):
        store_dir, materials, directory = _case(self.root, "2026-12", status="unposted")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials)
        first = _run(directory, store_dir, self.root, "2026-12", A.EXEC_2026_12)
        self.assertEqual(first.result.execution_record.decision, "new")
        before = first.result.to_dict()

        source = A.module_source(
            materials["asset-ledger.json"], materials["depreciation-policy.json"], "2026-12"
        )
        rerun = A.rerun_materials(
            materials,
            first.result,
            source,
            prior_raw=_raw_opening(store),
            status="unposted",
        )
        rerun_directory = os.path.join(self.root, "rerun")
        A.write_materials(rerun_directory, rerun)
        second = _run(rerun_directory, store_dir, self.root, "2026-12", EXEC_RERUN)
        record = second.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.status, "success")
        self.assertEqual(second.result.candidate_vouchers, ())
        self.assertEqual(second.result.details, ())
        self.assertEqual(record.previous_execution_id, A.EXEC_2026_12)
        self.assertIsNone(second.snapshot_draft)
        self.assertEqual(first.result.to_dict(), before)

    def test_book_opening_difference_carries_across_months(self):
        ledger = A.ledger_obj(
            assetId="000020",
            assetName="虚构零二零",
            originalCost="21415.93",
            residualValue="1070.80",
            usefulLifeMonths=36,
            inServiceDate="2024-06-15",
        )
        store_dir, materials, directory = _case(self.root, "2026-12", ledger=ledger)
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        opening, confirmation = A.book_confirmed_opening(
            materials["asset-ledger.json"],
            materials["depreciation-policy.json"],
            "2026-11",
            "16389.13",
        )
        A.seed_raw_opening(
            store_dir, materials["asset-ledger.json"], opening, confirmation
        )
        first = _run(directory, store_dir, self.root, "2026-12", A.EXEC_2026_12)
        first_outcome = first.holder["outcome"]
        self.assertEqual(first.result.execution_record.status, "success")
        self.assertEqual(first_outcome.amount_text, "565.14")
        self.assertEqual(first_outcome.cumulative_text, "16954.27")
        self.assertEqual(
            first_outcome.professional["opening"]["priorScheduleDelta"], "0.07"
        )
        _publish(first, store)

        store_dir2, _materials2, directory2 = _case(self.root, "2027-01", ledger=ledger)
        second = _run(directory2, store_dir, self.root, "2027-01", A.EXEC_2027_01)
        second_outcome = second.holder["outcome"]
        self.assertEqual(second.result.execution_record.status, "success")
        self.assertEqual(second_outcome.amount_text, "565.14")
        self.assertEqual(second_outcome.cumulative_text, "17519.41")
        self.assertEqual(
            second_outcome.professional["prior"]["cumulativeDepreciation"],
            "16954.27",
        )
        self.assertEqual(
            second_outcome.professional["opening"]["theoreticalOpeningCumulative"],
            "16954.20",
        )
        self.assertEqual(
            second_outcome.professional["opening"]["priorScheduleDelta"], "0.07"
        )

    def test_published_month_requires_explicit_history(self):
        store_dir, materials, directory = _case(self.root, "2026-12", status="notRequired")
        store = A.make_store(store_dir, materials["asset-ledger.json"])
        A.seed_opening(store_dir, materials)
        first = _run(directory, store_dir, self.root, "2026-12", A.EXEC_2026_12)
        _publish(first, store)

        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=EXEC_RERUN,
            started_at=A.start_of("2026-12"),
            out=os.path.join(self.root, "out-again"),
        )
        with self.assertRaises(EfsError) as caught:
            entry._shell_run(args)
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_ALREADY_PUBLISHED)

        source = A.module_source(
            materials["asset-ledger.json"], materials["depreciation-policy.json"], "2026-12"
        )
        rerun = A.rerun_materials(
            materials,
            first.result,
            source,
            prior_raw=_raw_opening(store),
            status="unposted",
        )
        rerun_directory = os.path.join(self.root, "rerun-history")
        A.write_materials(rerun_directory, rerun)
        out = os.path.join(self.root, "out-history")
        args = Namespace(
            materials=rerun_directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=EXEC_RERUN,
            started_at=A.start_of("2026-12"),
            out=out,
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(entry._shell_run(args), 0)
        with open(os.path.join(out, "summary.txt"), "r", encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("decision=duplicate", summary)
        self.assertIn("snapshotDraft=no", summary)


if __name__ == "__main__":
    unittest.main()

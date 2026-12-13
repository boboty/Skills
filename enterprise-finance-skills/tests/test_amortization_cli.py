"""EFS-03 independent entry point: run, verify, publish and exit codes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import test_amortization_support as A

import month_end_result as mer
from efs_core.canonical import canonical_bytes

ENTRY = os.path.join(A.SCRIPTS, "amortization_cli.py")


def _cli(*args):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", ENTRY] + list(args),
        cwd=A.ROOT,
        capture_output=True,
        text=True,
    )


def _write(path, obj):
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(obj))
        handle.write(b"\n")


class EntryPointTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs03-cli-")
        self.addCleanup(shutil.rmtree, self.root, True)
        materials = A.build_materials("2026-12")
        self.materials = materials
        self.mdir = os.path.join(self.root, "materials")
        A.write_materials(self.mdir, materials)
        self.store = os.path.join(self.root, "store")
        A.seed_opening(self.store, materials)

    def _run(self):
        out = os.path.join(self.root, "out")
        result = _cli(
            "run",
            "--materials",
            self.mdir,
            "--store",
            self.store,
            "--out",
            out,
            "--execution-id",
            A.EXEC_2026_12,
            "--started-at",
            A.start_of("2026-12"),
        )
        return result, out

    def _copy_outputs(self, out):
        for name in (
            "month-end-result.json",
            "execution-record.json",
            "amortization-result.json",
            "voucher.json",
        ):
            source = os.path.join(out, name)
            if os.path.isfile(source):
                shutil.copy(source, os.path.join(self.mdir, name))

    def test_help(self):
        result = _cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("fictional generic amortization", result.stdout)

    def test_run_writes_outputs_and_summary(self):
        result, out = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in (
            "month-end-result.json",
            "execution-record.json",
            "voucher.json",
            "amortization-result.json",
            "snapshot-draft.json",
            "summary.txt",
        ):
            self.assertTrue(os.path.isfile(os.path.join(out, name)), name)
        with open(os.path.join(out, "summary.txt"), "r", encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("status=success", summary)
        self.assertIn("decision=new", summary)
        self.assertIn("candidates=1", summary)

    def test_verify_accepts_recorded_result(self):
        result, out = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self._copy_outputs(out)
        verify = _cli("verify", "--materials", self.mdir, "--store", self.store)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertIn("EFS-03 verify: OK", verify.stdout)

    def test_verify_rejects_tampered_result(self):
        result, out = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self._copy_outputs(out)
        with open(
            os.path.join(self.mdir, "month-end-result.json"), encoding="utf-8"
        ) as handle:
            raw = mer.parse_month_end_result(json.loads(handle.read())).to_dict()
        raw["details"][0]["amount"] = "9999.00"
        _write(os.path.join(self.mdir, "month-end-result.json"), raw)
        verify = _cli("verify", "--materials", self.mdir, "--store", self.store)
        self.assertEqual(verify.returncode, 2)
        self.assertIn("EFS_VERIFY_FAILED", verify.stderr)

    def test_missing_material_returns_two(self):
        os.remove(os.path.join(self.mdir, "amortization-ledger.json"))
        result = _cli(
            "run",
            "--materials",
            self.mdir,
            "--store",
            self.store,
            "--out",
            os.path.join(self.root, "out"),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("EFS_FILE_MISSING", result.stderr)
        self.assertIn("decision=rejected", result.stdout)

    def test_publish_posted_end_to_end(self):
        result, out = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self._copy_outputs(out)
        assembled = A.run_month(
            self.mdir,
            self.store,
            os.path.join(self.root, "recompute"),
            A.EXEC_2026_12,
            A.start_of("2026-12"),
        )[0]
        confirmation, evidence = A.posted_confirmation(
            assembled, assembled.snapshot_draft
        )
        confirmation_path = os.path.join(self.root, "confirmation.json")
        evidence_path = os.path.join(self.root, "evidence.json")
        _write(confirmation_path, confirmation)
        _write(evidence_path, evidence)
        publish = _cli(
            "publish",
            "--materials",
            self.mdir,
            "--store",
            self.store,
            "--confirmation",
            confirmation_path,
            "--confirmation-evidence",
            evidence_path,
            "--result",
            os.path.join(out, "month-end-result.json"),
        )
        self.assertEqual(publish.returncode, 0, publish.stderr)
        self.assertIn("EFS-03 publish: OK", publish.stdout)


if __name__ == "__main__":
    unittest.main()

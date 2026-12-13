"""EFS-02 independent package: build, manifest, isolation and retention."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import asset_support as A

sys.path.insert(0, os.path.join(A.ROOT, "tools"))
import build_package as BP  # noqa: E402

EXAMPLES = os.path.join(A.ROOT, "examples", "assets", "v1")
ENTRY = os.path.join("scripts", "enterprise_month_end.py")


def _environment():
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return environment


def _verify_installed(package, cwd):
    materials = os.path.join(cwd, "materials")
    if os.path.isdir(materials):
        shutil.rmtree(materials)
    shutil.copytree(EXAMPLES, materials)
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-S",
            os.path.join(package, ENTRY),
            "verify",
            "--materials",
            materials,
            "--store",
            os.path.join(materials, "snapshot-store"),
        ],
        cwd=cwd,
        env=_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-package-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.unrelated = os.path.join(self.root, "unrelated")
        os.makedirs(self.unrelated)

    def test_build_manifest_and_run_from_install_directory(self):
        status, package, manifest = BP.build(self.root, "1.0.0")
        self.assertEqual(status, "built")
        self.assertEqual(manifest["skill"], "enterprise-month-end")
        self.assertEqual(manifest["skillVersion"], "1.0.0")
        self.assertEqual(manifest["moduleVersion"], "1.0.0")
        self.assertEqual(manifest["efsCoreVersion"], "1.0.0")
        self.assertEqual(manifest["contractVersion"], "v1")
        self.assertEqual(manifest["entryPoint"], ENTRY.replace(os.sep, "/"))
        self.assertEqual(len(manifest["contractClosure"]), 7)
        paths = {item["path"] for item in manifest["files"]}
        for expected in (
            "SKILL.md",
            "scripts/enterprise_month_end.py",
            "scripts/depreciation.py",
            "scripts/month_end_assembly.py",
            "scripts/month_end_result.py",
            "scripts/month_end_snapshot.py",
            "scripts/efs_core/__init__.py",
            "references/contracts/month-end-result.schema.json",
            "references/asset-ledger.md",
            "references/input-templates/asset-ledger.json",
        ):
            self.assertIn(expected, paths)
        self.assertEqual(BP.verify_package(package), [])

        installed = _verify_installed(package, self.unrelated)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertIn("EFS-02 verify: OK", installed.stdout)
        self.assertNotIn("EFS_LAYOUT_ERROR", installed.stderr)

        # The installed entry also runs a month against a fresh store.
        materials = os.path.join(self.unrelated, "materials")
        out = os.path.join(self.unrelated, "out")
        run = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                os.path.join(package, ENTRY),
                "run",
                "--materials",
                materials,
                "--store",
                os.path.join(self.unrelated, "fresh-store"),
                "--opening",
                os.path.join(materials, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(materials, "opening-confirmation.json"),
                "--out",
                out,
                "--execution-id",
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "--started-at",
                "2026-12-31T10:00:00Z",
            ],
            cwd=self.unrelated,
            env=_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("status=success", run.stdout)
        for name in ("month-end-result.json", "execution-record.json", "summary.txt"):
            self.assertTrue(os.path.isfile(os.path.join(out, name)))

    def test_older_package_is_retained_and_keeps_running(self):
        first_status, first, _manifest = BP.build(self.root, "1.0.0")
        self.assertEqual(first_status, "built")
        first_manifest_path = os.path.join(first, "manifest.json")
        with open(first_manifest_path, "rb") as handle:
            before = handle.read()

        second_status, second, _manifest = BP.build(self.root, "1.0.1")
        self.assertEqual(second_status, "built")
        self.assertTrue(os.path.isdir(first))
        self.assertTrue(os.path.isdir(second))
        self.assertEqual(BP.verify_package(first), [])
        self.assertEqual(BP.verify_package(second), [])
        with open(first_manifest_path, "rb") as handle:
            self.assertEqual(handle.read(), before)
        old = _verify_installed(first, self.unrelated)
        self.assertEqual(old.returncode, 0, old.stderr)

        repeat_status, repeated, _manifest = BP.build(self.root, "1.0.0")
        self.assertEqual(repeat_status, "unchanged")
        self.assertEqual(repeated, first)

    def test_tampered_package_is_detected(self):
        _status, package, _manifest = BP.build(self.root, "1.0.0")
        tampered = os.path.join(self.root, "tampered")
        shutil.copytree(package, tampered)
        with open(os.path.join(tampered, "scripts", "depreciation.py"), "ab") as handle:
            handle.write(b"\n# tampered\n")
        problems = BP.verify_package(tampered)
        self.assertTrue(any("digest mismatch: scripts/depreciation.py" in item for item in problems))
        self.assertEqual(BP.verify_package(package), [])

    def test_unexpected_file_is_detected(self):
        _status, package, _manifest = BP.build(self.root, "1.0.0")
        extra = os.path.join(package, "scripts", "backdoor.py")
        with open(extra, "w", encoding="utf-8") as handle:
            handle.write("raise SystemExit(0)\n")
        problems = BP.verify_package(package)
        self.assertIn("unexpected file: scripts/backdoor.py", problems)

    def test_build_refuses_to_overwrite_a_different_package(self):
        _status, package, _manifest = BP.build(self.root, "1.0.0")
        with open(os.path.join(package, "scripts", "depreciation.py"), "ab") as handle:
            handle.write(b"\n# changed\n")
        with self.assertRaises(BP.BuildError):
            BP.build(self.root, "1.0.0")
        # The old package is left in place, not replaced.
        self.assertTrue(os.path.isdir(package))


if __name__ == "__main__":
    unittest.main()

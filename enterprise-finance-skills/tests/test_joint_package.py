"""Installed enterprise-month-end package: five independent entries.

A new package version carries all five professional entries with their own
version metadata and a closed dependency set.  The test copies the built
package path, runs every module from an unrelated working directory, and keeps
an older package version intact.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import joint_support as J
from tests import support

sys.path.insert(0, os.path.join(support.ROOT, "tools"))
import build_package as BP  # noqa: E402

EXPECTED_MODULES = {
    ("generic-amortization", "1.1.0", "scripts/amortization_cli.py"),
    ("payroll-accrual", "1.2.0", "scripts/payroll_accrual.py"),
    ("periodic-expense-accrual", "1.1.0", "scripts/periodic_accrual.py"),
    ("profit-close", "1.2.0", "scripts/profit_close.py"),
}


def _environment():
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return environment


def _run(entry, arguments, cwd):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", entry] + list(arguments),
        cwd=cwd,
        env=_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


class JointPackageTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs-joint-pkg-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.unrelated = os.path.join(self.root, "unrelated")
        os.makedirs(self.unrelated)
        self.case = os.path.join(self.root, "case")
        J.write_case(self.case)

    def _build(self, version="2.0.0"):
        status, package, manifest = BP.build(self.root, version)
        self.assertEqual(status, "built")
        return package, manifest

    def test_manifest_carries_each_module_version_and_entry(self):
        package, manifest = self._build()
        self.assertEqual(manifest["skillVersion"], "2.0.0")
        # Legacy EFS-02 fields stay present for the original consumer.
        self.assertEqual(manifest["module"], "fixed-asset-depreciation")
        self.assertEqual(
            manifest["moduleVersion"], BP._source_versions()["moduleVersion"]
        )
        if BP._batch_module() is None:
            self.assertEqual(manifest["moduleVersion"], "1.0.0")
        self.assertEqual(manifest["entryPoint"], "scripts/enterprise_month_end.py")
        actual = {
            (item["module"], item["moduleVersion"], item["entryPoint"])
            for item in manifest["modules"]
        }
        # The fixed-asset module version comes from the actual source (1.0.0
        # without the batch module, 1.1.0 once it is present); the other four
        # modules are pinned.
        expected = set(EXPECTED_MODULES)
        expected.add(
            (
                "fixed-asset-depreciation",
                BP._source_versions()["moduleVersion"],
                "scripts/enterprise_month_end.py",
            )
        )
        self.assertEqual(actual, expected)
        self.assertEqual(len(manifest["contractClosure"]), 7)
        # Only the commands this source tree actually exposes are advertised.
        self.assertEqual(manifest["commands"], BP._commands())
        # Every batch product path installed in the package is advertised.
        for command in ("basis", "depreciate", "amortize", "accrue", "close"):
            self.assertIn(command, manifest["commands"])
        self.assertEqual(BP.verify_package(package), [])

    def test_installed_package_runs_all_five_modules(self):
        package, _manifest = self._build()
        scripts = os.path.join(package, "scripts")

        depreciation = os.path.join(self.case, "depreciation")
        out = os.path.join(depreciation, "out")
        os.makedirs(out)
        result = _run(
            os.path.join(scripts, "enterprise_month_end.py"),
            [
                "run",
                "--materials", depreciation,
                "--store", os.path.join(depreciation, "store"),
                "--out", out,
                "--opening", os.path.join(depreciation, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(depreciation, "opening-confirmation.json"),
                "--execution-id", J.EXECUTION_IDS["depreciation"],
                "--started-at", J.STARTED_AT,
            ],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stdout)

        amortization = os.path.join(self.case, "amortization")
        out = os.path.join(amortization, "out")
        os.makedirs(out)
        result = _run(
            os.path.join(scripts, "amortization_cli.py"),
            [
                "run",
                "--materials", amortization,
                "--store", os.path.join(amortization, "store"),
                "--out", out,
                "--opening", os.path.join(amortization, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(amortization, "opening-confirmation.json"),
                "--execution-id", J.EXECUTION_IDS["amortization"],
                "--started-at", J.STARTED_AT,
            ],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stdout)

        payroll = os.path.join(self.case, "payroll")
        out = os.path.join(payroll, "out")
        os.makedirs(out)
        result = _run(
            os.path.join(scripts, "payroll_accrual.py"),
            [
                "--input", payroll,
                "--output", os.path.join(out, "result.json"),
                "--execution-id", J.EXECUTION_IDS["payroll"],
                "--started-at", J.STARTED_AT,
            ],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stderr)

        periodic = os.path.join(self.case, "periodic-accrual")
        out = os.path.join(periodic, "out")
        os.makedirs(out)
        result = _run(
            os.path.join(scripts, "periodic_accrual.py"),
            [
                "run",
                "--materials", periodic,
                "--store", os.path.join(periodic, "store"),
                "--out", out,
                "--opening", os.path.join(periodic, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(periodic, "opening-confirmation.json"),
                "--execution-id", J.EXECUTION_IDS["periodic"],
                "--started-at", J.STARTED_AT,
            ],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stdout)

        result = _run(
            os.path.join(scripts, "profit_close.py"),
            [
                "--bundle", os.path.join(self.case, "profit-close", "bundle.json"),
                "--execution-id", J.EXECUTION_IDS["profit_close"],
                "--started-at", J.STARTED_AT,
            ],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        closing = json.loads(result.stdout)["monthEndResult"]
        self.assertEqual(closing["executionRecord"]["status"], "success")
        self.assertEqual(len(closing["candidateVouchers"]), 4)

    def test_older_package_version_keeps_running(self):
        first, first_manifest = self._build("2.0.0")
        with open(os.path.join(first, "manifest.json"), "rb") as handle:
            before = handle.read()
        second, second_manifest = self._build("2.0.1")
        self.assertTrue(os.path.isdir(first))
        self.assertTrue(os.path.isdir(second))
        self.assertEqual(BP.verify_package(first), [])
        self.assertEqual(BP.verify_package(second), [])
        with open(os.path.join(first, "manifest.json"), "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertEqual(first_manifest["modules"], second_manifest["modules"])
        # The retained package still starts its depreciation entry.
        result = _run(
            os.path.join(first, "scripts", "enterprise_month_end.py"),
            ["--help"],
            self.unrelated,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_same_version_is_not_overwritten_with_different_content(self):
        package, _manifest = self._build()
        with open(os.path.join(package, "scripts", "profit_close.py"), "ab") as handle:
            handle.write(b"\n# changed\n")
        with self.assertRaises(BP.BuildError):
            BP.build(self.root, "2.0.0")
        self.assertTrue(os.path.isdir(package))


if __name__ == "__main__":
    unittest.main()

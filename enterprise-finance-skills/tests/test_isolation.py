"""B13: the runtime closes over its own directory and writes nothing."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import support


def tree_state(root):
    state = {}
    for directory, _, files in os.walk(root):
        for name in files:
            path = os.path.join(directory, name)
            with open(path, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            stat = os.stat(path)
            state[os.path.relpath(path, root)] = (stat.st_size, stat.st_mtime_ns, digest)
    return state


class IsolationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.mkdtemp(prefix="efs01-isolated-")
        self.addCleanup(shutil.rmtree, self.temporary)
        self.package = os.path.join(self.temporary, "package")
        os.makedirs(self.package)
        shutil.copytree(
            os.path.join(support.ROOT, "efs_core"),
            os.path.join(self.package, "efs_core"),
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copy2(
            os.path.join(support.ROOT, "month_end_result.py"),
            os.path.join(self.package, "month_end_result.py"),
        )
        shutil.copytree(
            os.path.join(support.EXAMPLES), os.path.join(self.package, "examples", "v1")
        )
        self.unrelated = os.path.join(self.temporary, "unrelated")
        os.makedirs(self.unrelated)

    def run_cli(self, *arguments):
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        return subprocess.run(
            [sys.executable, "-I", "-B", "-S"]
            + list(arguments),
            cwd=self.unrelated,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_absolute_entry_runs_without_the_source_tree(self):
        script = os.path.join(self.package, "month_end_result.py")
        materials = os.path.join(self.package, "examples", "v1")
        completed = self.run_cli(script, "--verify", materials)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("EFS-01 verification: OK", completed.stdout)

    def test_verification_does_not_write_the_material_directory(self):
        script = os.path.join(self.package, "month_end_result.py")
        materials = os.path.join(self.package, "examples", "v1")
        before = tree_state(self.package)
        completed = self.run_cli(script, "--verify", materials)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        after = tree_state(self.package)
        self.assertEqual(before, after)

    def test_tampered_source_fails_without_echoing_values(self):
        source_path = os.path.join(self.package, "examples", "v1", "source.json")
        with open(source_path, "r", encoding="utf-8") as handle:
            source = json.load(handle)
        source["amount"] = "99.99"
        with open(source_path, "w", encoding="utf-8") as handle:
            json.dump(source, handle, ensure_ascii=False)
        script = os.path.join(self.package, "month_end_result.py")
        materials = os.path.join(self.package, "examples", "v1")
        before = tree_state(self.package)
        completed = self.run_cli(script, "--verify", materials)
        after = tree_state(self.package)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("EFS_VERIFY_FAILED", completed.stderr)
        self.assertIn("decision=rejected", completed.stdout)
        self.assertNotIn("99.99", completed.stderr)
        self.assertNotIn("10.005", completed.stderr)
        self.assertEqual(before, after)

    def test_missing_argument_returns_usage_exit_code(self):
        script = os.path.join(self.package, "month_end_result.py")
        completed = self.run_cli(script)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("EFS_USAGE", completed.stderr)

"""Exercise merging the same ZIP payloads transported by the composite actions."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / ".github/actions/merge-failed-outputs/merge.py"


class MergeTests(unittest.TestCase):
    """Exercise the merger with isolated producer archives."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.output = self.root / "all-failed-outputs-as-expected.zip"

    def producer(self, job, files):
        """Create a downloaded artifact for one test job."""
        directory = self.inputs / job
        directory.mkdir()
        with zipfile.ZipFile(directory / "outputs.zip", "w") as archive:
            for name, value in files.items():
                archive.writestr(name, value)

    def merge(self):
        """Run the merge script against the fixture artifacts."""
        return subprocess.run([sys.executable, SCRIPT, self.inputs, self.output], capture_output=True, text=True, check=False)

    def test_action_download_and_publication_paths(self):
        prepare, download, combine, upload = yaml.safe_load((SCRIPT.parent / "action.yml").read_text())["runs"]["steps"]
        step_outputs = self.root / "step-outputs"
        env = dict(
            os.environ,
            GITHUB_WORKSPACE=str(self.root),
            RUNNER_TEMP=str(self.root),
            GITHUB_OUTPUT=str(step_outputs),
            GITHUB_ACTION_PATH=str(SCRIPT.parent),
        )
        subprocess.run(["bash", "-ec", prepare["run"]], env=env, check=True)
        values = dict(line.split("=", 1) for line in step_outputs.read_text().splitlines())
        self.inputs = Path(download["with"]["path"].replace("${{ steps.staging.outputs.temp }}", values["temp"]))
        self.assertTrue(self.inputs.is_dir())
        self.assertEqual(download["with"]["pattern"], "golden-outputs-${{ github.run_attempt }}-*")
        env["TEMP_DIR"] = values["temp"]
        step_outputs.write_text("")
        subprocess.run(["bash", "-ec", combine["run"]], env=env, check=True)
        self.assertEqual(step_outputs.read_text(), "")
        # download-artifact@v7 extracts a single pattern match directly into its destination.
        with zipfile.ZipFile(self.inputs / "outputs.zip", "w") as payload:
            payload.writestr(".hidden/case/expected", b"data")
        subprocess.run(["bash", "-ec", combine["run"]], env=env, check=True)
        archive = Path(step_outputs.read_text().strip().removeprefix("archive="))
        self.assertEqual(archive.name, "all-failed-outputs-as-expected.zip")
        self.assertIs(upload["with"]["archive"], False)
        with zipfile.ZipFile(archive) as result:
            self.assertEqual(result.namelist(), [".hidden/case/expected"])

    def test_merge(self):
        path = ".tests/simple/expected"
        self.producer("latest", {path: b"\xff"})
        self.producer("head", {path: b"\xff", "nested/expected": b""})
        result = self.merge()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(sorted(archive.namelist()), [path, "nested/expected"])
            self.assertEqual(archive.read(path), b"\xff")

    def test_conflict(self):
        for job in ("latest", "head"):
            self.producer(job, {"case/expected": job.encode()})
        result = self.merge()
        self.assertNotEqual(result.returncode, 0)
        for word in ("case/expected", "latest", "head"):
            self.assertIn(word, result.stderr)
        self.assertFalse(self.output.exists())

    def test_directory_conflict(self):
        self.producer("one", {"case/expected/nested/expected": b""})
        self.producer("two", {"case/expected": b""})
        result = self.merge()
        self.assertNotEqual(result.returncode, 0)
        for word in ("case/expected", "one", "two"):
            self.assertIn(word, result.stderr)
        self.assertFalse(self.output.exists())

    def test_unsafe(self):
        self.producer("latest", {"../escape/expected": b""})
        self.assertNotEqual(self.merge().returncode, 0)
        self.assertFalse(self.output.exists())

    def test_no_inputs(self):
        self.assertEqual(self.merge().returncode, 0)
        self.assertFalse(self.output.exists())

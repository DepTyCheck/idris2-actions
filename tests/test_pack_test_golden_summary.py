"""Exercise the composite action with a Pack process in an isolated checkout."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/pack-test-golden-summary"


class GoldenSummaryTests(unittest.TestCase):
    """Run the action script with recorded runner output."""

    def setUp(self):
        fixture = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, fixture)
        self.root = fixture / "checkout"
        self.root.mkdir()
        (self.root / "nested").mkdir()
        pack = self.root / "pack"
        pack.write_text(
            '#!/bin/sh\npwd >> "$GITHUB_WORKSPACE/args"\nprintf "%s\\n" "$@" >> "$GITHUB_WORKSPACE/args"\nprintf "%s" "$LOG" >&2\nexit "$RC"\n'
        )
        pack.chmod(0o755)
        self.summary = self.root / "summary"
        self.summary.write_text("Earlier summary\n")

    def invoke(self, log, rc, **inputs):
        """Run the action with stubbed Pack output and return its step summary."""
        env = dict(
            os.environ,
            PATH=f"{self.root}:{os.environ['PATH']}",
            PACKAGE="example",
            WORKING_DIRECTORY="nested",
            GITHUB_WORKSPACE=str(self.root),
            GITHUB_STEP_SUMMARY=str(self.summary),
            LOG=log,
            RC=str(rc),
            TEST_ROOT="",
            TEST_FILTER="",
        )
        prepare, checkout, run = yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"]
        outputs = self.root / "step-outputs"
        env.update(GITHUB_OUTPUT=str(outputs), ACTION_REF="v1", ACTION_REPOSITORY="DepTyCheck/idris2-actions")
        subprocess.run(["bash", "-ec", prepare["run"]], cwd=self.root, env=env, check=True)
        values = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
        self.assertEqual(values["ref"], "v1")
        self.assertEqual(values["repository"], "DepTyCheck/idris2-actions")
        self.assertEqual(checkout["uses"], "actions/checkout@v7")
        env["SCRIPTS_CHECKOUT"] = values["path"]
        scripts = checkout["with"]["sparse-checkout"].strip("/")
        shutil.copytree(ROOT / scripts, self.root / values["path"] / scripts)
        script = run["run"]
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", script], cwd=self.root, env={**env, **inputs}, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, rc, result.stderr)
        self.assertIn(log, result.stdout)
        return self.summary.read_text()

    def test_pack_toml_test_ipkg(self):
        (self.root / "pack.toml").write_text(
            '[custom.all.other]\ntype = "local"\npath = "."\ntest = "other/test.ipkg"\n'
            '[custom.all.example]\ntype = "local"\npath = "examples/foo"\ntest = "golden suite/tests.ipkg"\n'
        )
        case = self.root / "examples/foo/golden suite/simple"
        case.mkdir(parents=True)
        (case / "output").write_text("actual")
        report = self.invoke("0/1 tests successful\nFailing tests:\nsimple\n", 1)
        self.assertIn("examples/foo/golden suite/simple/output", report)
        self.assertIn("```idris\nactual\n```", report)

    def test_explicit_root_overrides_pack_toml(self):
        (self.root / "nested/pack.toml").write_text('[custom.all.example]\ntype = "local"\npath = "."\ntest = "other/tests.ipkg"\n')
        report = self.invoke("0/1 tests successful\nFailing tests:\nsimple\n", 1, TEST_ROOT="custom")
        self.assertIn("custom/simple/output", report)

    def test_filtered_failure(self):
        for case in ["first case", "other", "stale"]:
            directory = self.root / "suite" / case
            directory.mkdir(parents=True)
            (directory / "output").write_text(f"{case}\nshared <line>\n")
        report = self.invoke(
            "diff --git\n0/2 tests successful\nFailing tests:\nfirst case\nother\n[ fatal ] Error\n", 7, TEST_ROOT="suite", TEST_FILTER="two words"
        )
        self.assertEqual((self.root / "args").read_text().splitlines(), [str(self.root / "nested"), "test", "example", "two words"])
        self.assertTrue(report.startswith("Earlier summary\n"))
        for case in ["first case", "other"]:
            self.assertIn(f"suite/{case}/output", report)
            self.assertIn(f"<code>suite/{case}/output</code>\n\n```idris\n{case}\nshared <line>\n```", report)
        self.assertEqual(report.count("\n---\n"), 1)
        for excluded in ["<details>", "diff --git", "stale", "[ fatal ]"]:
            self.assertNotIn(excluded, report)

    def test_output_with_markdown_fence(self):
        directory = self.root / "nested/tests/fenced"
        directory.mkdir(parents=True)
        (directory / "output").write_text("a\n```\n---\nb")
        report = self.invoke("0/1 tests successful\nFailing tests:\nfenced\n", 1)
        self.assertIn("````idris\na\n```\n---\nb\n````\n", report)

    def test_success(self):
        self.assertEqual(self.invoke("passed", 0), "Earlier summary\n")
        self.assertEqual((self.root / "args").read_text().splitlines(), [str(self.root / "nested"), "test", "example"])

    def test_missing_and_external_outputs(self):
        directory = self.root / "nested/tests/external"
        directory.mkdir(parents=True)
        (directory / "output").symlink_to(self.root / "args")
        report = self.invoke("0/2 tests successful\nFailing tests:\nmissing\nexternal\n", 1)
        self.assertIn("nested/tests/missing/output", report)
        self.assertIn("nested/tests/external/output", report)
        self.assertNotIn(str(self.root), report)

    def test_incomplete_footer(self):
        report = self.invoke("0/2 tests successful\nFailing tests:\none\n[ fatal ] interrupted\n", 1)
        self.assertIn("nested/tests/one/output", report)
        self.assertIn("1 of 2", report)
        self.assertIn("[ fatal ] interrupted", report)

    def test_root_symlink_loop(self):
        (self.root / "loop").symlink_to("loop")
        report = self.invoke("0/1 tests successful\nFailing tests:\none\n", 1, TEST_ROOT="loop")
        self.assertIn("loop/one/output", report)
        self.assertIn("Output file unavailable", report)

    def test_output_outside_checkout(self):
        outside = self.root.parent / "outside"
        outside.write_text("external content")
        case = self.root / "nested/tests/one"
        case.mkdir(parents=True)
        (case / "output").symlink_to(outside)
        report = self.invoke("0/1 tests successful\nFailing tests:\none\n", 1)
        self.assertIn("Output file unavailable", report)
        self.assertNotIn("external content", report)

    def test_early_failure(self):
        lines = "".join(f"line {i}\n" for i in range(30)) + "x" * 3000 + "\n"
        report = self.invoke(lines + "compiler <error>\n", 23)
        self.assertIn("23", report)
        self.assertIn(lines + "compiler &lt;error&gt;", report)

    def test_outputs_fit_together(self):
        directory = self.root / "nested/tests/big"
        directory.mkdir(parents=True)
        (directory / "output").write_bytes(b"a" * 600000 + b"END")
        report = self.invoke("0/2 tests successful\nFailing tests:\nbig\nmissing\n", 1)
        self.assertIn("END\n```", report[-400:])
        self.assertNotIn("truncated", report[-400:])

    def test_large_output(self):
        directory = self.root / "nested/tests/large"
        directory.mkdir(parents=True)
        (directory / "output").write_text("<" * 1100000)
        report = self.invoke("0/2 tests successful\nFailing tests:\nlarge\nmissing\n", 1)
        self.assertLessEqual(len(report.encode()), 1024 * 1024)
        self.assertIn("truncated", report)
        self.assertIn("nested/tests/missing/output", report)

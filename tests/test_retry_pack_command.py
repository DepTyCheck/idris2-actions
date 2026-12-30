"""Check pack command retries and working directories."""

import unittest

import yaml
from workflow_helpers import ROOT, WORKFLOW, WorkflowTestCase, step


class RetryPackCommandTests(WorkflowTestCase):
    """Check pack command retries and working directories."""

    def test_bleeding_edge_pin_is_not_retried(self):
        action = "$/.github/actions/retry-pack-command"
        steps = WORKFLOW["jobs"]["build"]["steps"]
        restore_index = steps.index(step("build", "Restore build cache"))
        pin = step("build", "Pin bleeding-edge Idris2 commit")
        fetch = step("build", "Switch to the bleeding edge compiler")
        pin_index = steps.index(pin)
        self.assertEqual(pin["if"], "matrix.collection == 'HEAD'")
        self.assertEqual(fetch["if"], "matrix.collection == 'HEAD'")
        self.assertGreater(pin_index, restore_index)
        self.assertLess(pin_index, steps.index(fetch))
        self.assertEqual(fetch["uses"], action)
        self.assertEqual(fetch["with"]["command"], "pack fetch")
        self.assertEqual(fetch["with"]["working-directory"], "${{ env.PROJECT_DIR }}")
        self.assertNotIn("pack ", pin["run"])
        self.assertIn('commit = "latest:main"', pin["run"])
        self.assertIn("[idris2]", pin["run"])
        self.run_script(pin["run"])
        self.run_script(pin["run"])
        pinned = (self.project / "pack.toml").read_text(encoding="utf-8")
        self.assertEqual(pinned.count('commit = "latest:main"'), 1)
        self.assertNotIn("pack.toml", self.retry_script())

    def pack_attempts(self, body):
        """Stub pack and sleep, recording invocations and sleep arguments."""
        log = self.root / "pack-invocations"
        sleeps = self.root / "sleeps"
        log.unlink(missing_ok=True)
        sleeps.unlink(missing_ok=True)
        self.env["PACK_LOG"] = str(log)
        self.env["SLEEP_LOG"] = str(sleeps)
        self.stub("sleep", 'echo "$1" >> "$SLEEP_LOG"')
        self.stub("pack", body)
        return log, sleeps

    def warnings_of(self, result):
        """Return GitHub warning lines from a script run."""
        return [line for line in result.stdout.splitlines() if line.startswith("::warning::")]

    # pylint: disable-next=too-many-statements
    def test_retry_pack_command_on_ls_remote(self):
        script = self.retry_script()
        self.env["COMMAND"] = "pack fetch"
        self.env["WORKING_DIRECTORY"] = str(self.project)
        self.env["RETRY_PAUSE_SECONDS"] = "0"
        real_error = """echo 'Command: "git" "ls-remote" "https://git.sr.ht/~janus/utf8" "master"' >&2; exit 1"""

        log, _sleeps = self.pack_attempts(f"""
echo "$*" >> "$PACK_LOG"
if [ "$(grep -c . "$PACK_LOG")" -eq 1 ]; then
  {real_error}
fi
""")
        result = self.run_script(script)
        warnings = self.warnings_of(result)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["fetch", "fetch"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("retry 1 of 3", warnings[0])
        self.assertNotIn("git.sr.ht", warnings[0])

        log, sleeps = self.pack_attempts(f"""
echo "$*" >> "$PACK_LOG"
{real_error}
""")
        result = self.run_script(script, check=False)
        warnings = self.warnings_of(result)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 4)
        self.assertEqual(len(warnings), 3)
        for number, warning in enumerate(warnings, start=1):
            self.assertIn(f"retry {number} of 3", warning)
        self.assertEqual(sleeps.read_text(encoding="utf-8").splitlines(), ["0", "0", "0"])

        log, sleeps = self.pack_attempts("""
echo "$*" >> "$PACK_LOG"
echo "[ fatal ] other" >&2
exit 7
""")
        result = self.run_script(script, check=False)
        self.assertEqual(result.returncode, 7)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["fetch"])
        self.assertNotIn("::warning::", result.stdout)
        self.assertFalse(sleeps.exists())

        log, sleeps = self.pack_attempts("""
echo "$*" >> "$PACK_LOG"
echo 'Command: "git" "ls-remote"'
exit 0
""")
        result = self.run_script(script)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["fetch"])
        self.assertEqual(self.warnings_of(result), [])
        self.assertFalse(sleeps.exists())

        self.env.pop("RETRY_PAUSE_SECONDS")
        _log, sleeps = self.pack_attempts(f"""
echo "$*" >> "$PACK_LOG"
if [ "$(grep -c . "$PACK_LOG")" -eq 1 ]; then
  {real_error}
fi
""")
        self.run_script(script)
        self.assertEqual(sleeps.read_text(encoding="utf-8").strip(), "30")

    def test_switch_collection_retries_git_fetch(self):
        switch = step("build", "Switch collection")
        self.env.update(COMMAND=switch["with"]["command"], EFFECTIVE_COLLECTION="HEAD", WORKING_DIRECTORY=str(self.project))
        log, sleeps = self.pack_attempts("""
echo "$*" >> "$PACK_LOG"
if [ "$(wc -l < "$PACK_LOG")" -eq 1 ]; then
  echo 'Command: "git" "fetch" "origin"' >&2
  exit 1
fi
""")
        result = self.run_script(self.retry_script())
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["switch HEAD", "switch HEAD"])
        self.assertEqual(sleeps.read_text(encoding="utf-8").strip(), "30")
        self.assertIn('Command: "git" "fetch"', self.warnings_of(result)[0])

    def test_relative_project_dir_is_applied_once(self):
        action = yaml.safe_load((ROOT / ".github/actions/retry-pack-command/action.yml").read_text(encoding="utf-8"))
        step_def = action["runs"]["steps"][0]
        self.assertNotIn("working-directory", step_def)
        nested = self.project / "lib"
        nested.mkdir()
        self.env["WORKING_DIRECTORY"] = "lib"
        self.env["COMMAND"] = "pwd -P"
        self.env["RETRY_PAUSE_SECONDS"] = "0"
        result = self.run_script(step_def["run"])
        self.assertIn(str(nested), result.stdout)


if __name__ == "__main__":
    unittest.main()

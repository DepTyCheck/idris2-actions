"""Check job wiring, package inspection and artifact restoration."""

import re
import shutil
import subprocess
import tarfile
import unittest
from pathlib import Path

import yaml
from workflow_helpers import CUSTOM, ROOT, WORKFLOW, WorkflowTestCase, step


class WorkflowTests(WorkflowTestCase):
    """Check job wiring, package inspection and artifact restoration."""

    def test_golden_summary_workflow_inputs(self):
        action = step("test", "Test ${{ needs.build.outputs.package }}")
        self.assertEqual(action["uses"], "$/.github/actions/pack-test-golden-summary")
        self.assertEqual(
            action["with"],
            {
                "package": "${{ needs.build.outputs.package }}",
                "working-directory": "${{ needs.build.outputs.project_dir }}",
                "test-root": "${{ inputs.test_root }}",
                "upload-failed-test-outputs-artifacts": "${{ inputs.upload_failed_test_outputs_artifacts }}",
                "producer": "${{ needs.build.outputs.package }}-${{ matrix.collection }}",
            },
        )

    def test_merge_after_matrix(self):
        inputs = WORKFLOW[True]["workflow_call"]["inputs"]
        job = WORKFLOW["jobs"]["merge-failed-outputs"]
        self.assertEqual(job["needs"], "test")
        self.assertIs(inputs["upload_failed_test_outputs_artifacts"]["default"], True)
        self.assertEqual(job["if"], "${{ !cancelled() && inputs.upload_failed_test_outputs_artifacts }}")

    def test_build_and_test_job_names_share_package_and_collection(self):
        def substring(job, prefix):
            name = WORKFLOW["jobs"][job]["name"]
            self.assertTrue(name.startswith(f"{prefix} "), name)
            rest = name.removeprefix(f"{prefix} ")
            return re.sub(r"\$\{\{ needs\.[^}]+\.outputs\.package \}\}", "package", rest)

        shared = "package (${{ matrix.collection }})"
        self.assertEqual(substring("build", "Build"), shared)
        self.assertEqual(substring("test", "Test"), shared)

    def test_test_job_runs_after_a_failed_build_unless_cancelled(self):
        self.assertEqual(WORKFLOW["jobs"]["test"]["if"], "${{ !cancelled() && inputs.run_tests }}")

    def restore_steps(self):
        """Load restore steps by display name."""
        action = yaml.safe_load((ROOT / ".github/actions/restore-pack-state/action.yml").read_text(encoding="utf-8"))
        return {s["name"]: s for s in action["runs"]["steps"]}

    def test_restore_is_direct_named_download(self):
        action = yaml.safe_load((ROOT / ".github/actions/restore-pack-state/action.yml").read_text(encoding="utf-8"))
        self.assertEqual(set(action["inputs"]), {"state"})
        self.assertNotIn("outputs", action)
        self.assertEqual(len(action["runs"]["steps"]), 2)
        download = self.restore_steps()["Download the packed build"]
        self.assertEqual(download["with"], {"name": "${{ inputs.state }}"})
        self.assertNotIn("continue-on-error", download)
        self.env["STATE"] = "missing-state"
        script = self.restore_steps()["Untar the pack state and build dir"]["run"]
        self.assertNotEqual(self.run_script(script, False).returncode, 0)
        (self.root / "missing-state.tar").write_text("corrupt archive", encoding="utf-8")
        self.assertNotEqual(self.run_script(script, False).returncode, 0)

    def test_restore_uses_emitted_artifact_handles(self):
        upload = step("build", "Upload pack state and build dir")["with"]
        self.assertEqual(upload["state"], "${{ matrix.state }}")
        self.assertNotIn("label", upload)
        self.assertNotIn("package", upload)
        self.assertNotIn("collection", upload)
        outputs = WORKFLOW["jobs"]["build"]["outputs"]
        self.assertEqual(
            outputs["build_n_test_matrix"],
            "${{ needs.get-upstream-matrix.outputs.build_n_test_matrix }}",
        )
        self.assertNotIn("collections", outputs)
        self.assertNotIn("pack_states", outputs)
        matrix = WORKFLOW["jobs"]["test"]["strategy"]["matrix"]
        self.assertEqual(
            matrix["include"],
            "${{ fromJSON(needs.build.outputs.build_n_test_matrix) }}",
        )
        self.assertNotIn("collection", matrix)
        self.assertNotIn("state", matrix)
        self.assertEqual(
            step("test", "Restore the cached build")["with"]["state"],
            "${{ matrix.state }}",
        )

    def test_source_hash_with_optional_config_and_source_directory(self):
        ipkg = self.project / "example.ipkg"
        ipkg.write_text("package example\n", encoding="utf-8")
        self.env["IPKG_PATH"] = str(ipkg)
        script = step("get-upstream-matrix", "Inspect package")["run"]
        self.run_script(script)
        original = self.values()["hash"]
        (self.project / "pack.toml").write_text(CUSTOM, encoding="utf-8")
        self.run_script(script)
        self.assertNotEqual(self.values()["hash"], original)
        configured = self.values()["hash"]
        (self.project / "src").mkdir()
        (self.project / "src/Main.idr").write_text("module Main\n", encoding="utf-8")
        self.run_script(script)
        self.assertNotEqual(self.values()["hash"], configured)

    def test_inspect_package(self):
        script = step("get-upstream-matrix", "Inspect package")["run"]
        self.env["IPKG_PATH"] = ""
        self.assertNotEqual(self.run_script(script, False).returncode, 0)
        ipkg = self.project / "example.ipkg"
        for builddir, expected in (("-- builddir = ignored", "build"), ('builddir = "output"', "output")):
            ipkg.write_text(f"package example\n{builddir}\n", encoding="utf-8")
            self.run_script(script)
            result = self.values()
            self.assertEqual(result["package"], "example")
            self.assertEqual(result["build_dir"], expected)
            self.assertEqual(result["project_dir"], ".")
            self.assertEqual(result["ipkg"], "./example.ipkg")
            self.assertRegex(result["hash"], r"^[a-f0-9]{16}$")
        (self.project / "other.ipkg").touch()
        self.assertNotEqual(self.run_script(script, False).returncode, 0)
        self.env["IPKG_PATH"] = "missing.ipkg"
        self.assertNotEqual(self.run_script(script, False).returncode, 0)
        nested = self.project / "nested"
        nested.mkdir()
        (nested / "lib.ipkg").write_text("package nested\n", encoding="utf-8")
        self.env["IPKG_PATH"] = "nested/lib.ipkg"
        self.run_script(script)
        self.assertEqual(self.values()["project_dir"], "nested")
        self.assertEqual(self.values()["package"], "nested")
        self.assertNotIn("GITHUB_ENV", script)
        outputs = WORKFLOW["jobs"]["get-upstream-matrix"]["outputs"]
        for key in ("package", "project_dir", "build_dir", "hash"):
            self.assertEqual(outputs[key], "${{ steps.inspect.outputs." + key + " }}")

    # pylint: disable-next=too-many-locals,too-many-statements
    def test_artifact_round_trip(self):
        upload = yaml.safe_load((ROOT / ".github/actions/upload-pack-state/action.yml").read_text(encoding="utf-8"))
        for mode in ("default", "pack", "xdg"):
            with self.subTest(mode=mode):
                directories = {}
                for kind, default, xdg in (
                    ("USER", ".config/pack", "CONFIG"),
                    ("STATE", ".local/state/pack", "STATE"),
                    ("CACHE", ".cache/pack", "CACHE"),
                    ("BIN", ".local/bin", None),
                ):
                    self.env.pop(f"PACK_{kind}_DIR", None)
                    if xdg:
                        self.env.pop(f"XDG_{xdg}_HOME", None)
                    if mode == "pack":
                        directory = self.root / f"explicit-{kind}"
                        self.env[f"PACK_{kind}_DIR"] = str(directory)
                    elif mode == "xdg" and xdg:
                        base = self.root / f"xdg-{kind}"
                        self.env[f"XDG_{xdg}_HOME"] = str(base)
                        directory = base / "pack"
                    else:
                        directory = Path(self.env["HOME"]) / default
                    directory.mkdir(parents=True, exist_ok=True)
                    (directory / "marker").write_text(kind, encoding="utf-8")
                    directories[kind] = directory
                compiler = directories["STATE"] / "install/41b6/idris2/bin/idris2"
                compiler.parent.mkdir(parents=True, exist_ok=True)
                compiler.write_text("#!/bin/sh\necho custom-compiler\n", encoding="utf-8")
                compiler.chmod(0o755)
                launcher = directories["BIN"] / "idris2"
                launcher.unlink(missing_ok=True)
                launcher.symlink_to(compiler)
                (self.project / "pack.toml").write_text(CUSTOM, encoding="utf-8")
                build = self.project / "build"
                build.mkdir(exist_ok=True)
                (build / "Main.ttc").write_text("compiled", encoding="utf-8")
                result = self.name_states(CUSTOM)
                self.assertEqual(set(upload["inputs"]), {"state", "project_dir", "build_dir"})
                self.assertTrue(upload["inputs"]["state"]["required"])
                self.env["STATE"] = result["pack_state"]
                self.resolve_directories()
                self.run_script(next(s for s in upload["runs"]["steps"] if s["name"] == "Tar the pack state and build dir")["run"])
                archive = self.root / f"{self.env['STATE']}.tar"
                with tarfile.open(archive) as packed:
                    members = {m.name for m in packed.getmembers()}
                    self.assertIn(str(compiler).lstrip("/"), members)
                    for directory in directories.values():
                        self.assertIn(str(directory / "marker").lstrip("/"), members)
                for directory in directories.values():
                    shutil.rmtree(directory)
                shutil.rmtree(build)
                (self.project / "pack.toml").unlink()
                self.run_script(self.restore_steps()["Untar the pack state and build dir"]["run"])
                self.assertTrue(launcher.is_symlink())
                self.assertEqual(
                    subprocess.check_output([str(launcher)], text=True).strip(),
                    "custom-compiler",
                )
                self.assertEqual((self.project / "pack.toml").read_text(encoding="utf-8"), CUSTOM)
                self.assertEqual((build / "Main.ttc").read_text(encoding="utf-8"), "compiled")
                for kind, directory in directories.items():
                    self.assertEqual((directory / "marker").read_text(encoding="utf-8"), kind)

    def test_build_uses_published_state(self):
        matrix = WORKFLOW["jobs"]["build"]["strategy"]["matrix"]
        self.assertEqual(
            matrix["include"],
            "${{ fromJSON(needs.get-upstream-matrix.outputs.build_n_test_matrix) }}",
        )
        self.assertNotIn("collection", matrix)
        restore = step("build", "Restore build cache")
        save = step("build", "Save build cache")
        self.assertEqual(restore["with"]["key"], "${{ matrix.state }}")
        self.assertEqual(save["with"]["key"], "${{ matrix.state }}")
        script = step("build", "Compute cache key with pack state")["run"]
        self.assertNotIn("build-state-v2", script)
        self.assertNotIn("pack-state-v3", script)
        self.assertNotIn(
            "build-state-v2",
            (ROOT / ".github/workflows/build-and-test.yml").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()

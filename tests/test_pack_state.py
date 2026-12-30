"""Check collection resolution, pack directories and cache keys."""

import json
import unittest
from pathlib import Path

import yaml
from workflow_helpers import CUSTOM, ROOT, WORKFLOW, WorkflowTestCase, step


class PackStateTests(WorkflowTestCase):
    """Check collection resolution, pack directories and cache keys."""

    def prepare_cache(self):
        """Create collection metadata and run cache-path preparation."""
        self.env["COLLECTIONS"] = '["latest"]'
        self.env["COMPILER_HASH"] = ""
        self.env["OS_VERSION_ID"] = "24.04"
        self.env["CHEZ_VERSION"] = "10.0.0"
        self.write_os_release()
        self.stub("chezscheme", 'echo "Chez Scheme Version 10.0.0" >&2')
        self.seed_pack_db()
        Path(self.env["GITHUB_OUTPUT"]).write_text("", encoding="utf-8")
        self.resolve_collections(self.env["COLLECTIONS"])
        self.run_script(step("get-upstream-matrix", "Name pack states")["run"])
        row = json.loads(self.values()["build_n_test_matrix"])[0]
        self.env["EFFECTIVE_COLLECTION"] = row["effective_collection"]
        self.env["CACHE_KEY"] = row["state"]
        Path(self.env["GITHUB_OUTPUT"]).write_text("", encoding="utf-8")
        self.run_script(step("build", "Compute cache key with pack state")["run"])
        self.env.update(self.values("GITHUB_ENV"))
        return self.env["CACHE_KEY"]

    def test_combined_cache_paths(self):
        self.prepare_cache()
        paths = Path(self.env["GITHUB_OUTPUT"]).read_text(encoding="utf-8").split("cache_paths<<EOF\n")[-1].split("\nEOF")[0].splitlines()
        self.assertEqual(
            set(paths),
            {
                str(self.project / "build"),
                *(
                    self.env[key]
                    for key in (
                        "PACK_USER_DIR",
                        "PACK_STATE_DIR",
                        "PACK_CACHE_DIR",
                        "PACK_BIN_DIR",
                    )
                ),
            },
        )
        restore = step("build", "Restore build cache")
        save = step("build", "Save build cache")
        self.assertEqual(restore["with"]["path"], "${{ steps.cache-key.outputs.cache_paths }}")
        self.assertEqual(save["with"]["path"], restore["with"]["path"])
        self.assertNotIn(str(self.project / "pack.toml"), paths)
        self.assertNotIn("restore-keys", restore["with"])

    def test_effective_collections(self):
        db = self.seed_pack_db()
        (db.parent / "pack.toml").write_text('collection="nightly-260101"', encoding="utf-8")
        names = ["latest", "HEAD", "nightly-260101"]
        rows = self.resolve_collections(json.dumps(names))
        self.assertEqual([r["collection"] for r in rows], names)
        self.assertEqual([r["effective_collection"] for r in rows], ["nightly-260102", "HEAD", "nightly-260101"])
        for row in rows:
            self.assertEqual(row["pack_collection_db"], str(db / (row["effective_collection"] + ".toml")))
        self.assertEqual((db / "nightly-260102.toml").read_text().strip(), "nightly-260102 latest")
        self.assertEqual((db / "nightly-260101.toml").read_text().strip(), "nightly-260101 latest")
        self.assertEqual((db / "HEAD.toml").read_text().strip(), "nightly-260102 HEAD")
        self.assertEqual(self.values()["latest_tag"], "nightly-260102")
        self.assertEqual(self.resolve_collections("[]"), [])
        for name in ('quote"name', "back\\slash"):
            (db / f"{name}.toml").touch()
            self.assertEqual(self.resolve_collections(json.dumps([name]))[0]["collection"], name)

    def test_collection_jobs_install_python(self):
        for job in ("get-upstream-matrix", "build"):
            steps = WORKFLOW["jobs"][job]["steps"]
            install = step(job, "Install git, Python and TOML parser")
            resolve = next(s for s in steps if s.get("uses") == "$/.github/actions/effective-pack-collection")
            self.assertLess(steps.index(install), steps.index(resolve))
            self.assertIn("python3", install["with"]["command"].split())

    def test_build_loads_selected_tag_without_resolving_or_hashing(self):
        self.resolve_directories()
        action = yaml.safe_load((Path(self.env["GITHUB_ACTION_PATH"]) / "action.yml").read_text(encoding="utf-8"))
        self.env.update(EFFECTIVE_COLLECTION="HEAD", LATEST_TAG="nightly-260101")
        self.run_script(action["runs"]["steps"][0]["run"])
        db = Path(self.env["PACK_STATE_DIR"]) / "db"
        self.assertEqual((db / "HEAD.toml").read_text().strip(), "nightly-260101 HEAD")
        self.assertFalse(Path(self.env["GITHUB_OUTPUT"]).exists())

        # A stale cached HEAD must not hide a missing matrix tag.
        self.env["LATEST_TAG"] = ""
        result = self.run_script(action["runs"]["steps"][0]["run"], False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HEAD requires a nightly tag", result.stderr)

    def test_invalid_effective_collections(self):
        self.seed_pack_db()
        action = yaml.safe_load((ROOT / ".github/actions/effective-pack-collection/action.yml").read_text(encoding="utf-8"))
        for value in ("bad", "{}", "null", "1", "[null]", '[""]', "[1]", '["../HEAD"]', '["."]', '[".."]', '["missing"]', '["line\\nname"]'):
            with self.subTest(value=value):
                self.env["COLLECTIONS"] = value
                self.assertNotEqual(self.run_script(action["runs"]["steps"][0]["run"], False).returncode, 0)
        self.stub("git", "exit 0")
        (Path(self.env["PACK_STATE_DIR"]) / "db/HEAD.toml").touch()
        self.env["COLLECTIONS"] = '["latest"]'
        self.assertNotEqual(self.run_script(action["runs"]["steps"][0]["run"], False).returncode, 0)

    def test_pack_directory_resolution(self):
        for kind, suffix, xdg in (
            ("USER", ".config/pack", "CONFIG"),
            ("STATE", ".local/state/pack", "STATE"),
            ("CACHE", ".cache/pack", "CACHE"),
            ("BIN", ".local/bin", None),
        ):
            key = f"PACK_{kind}_DIR"
            self.env[key] = ""
            if xdg:
                self.env[f"XDG_{xdg}_HOME"] = ""
            self.resolve_directories()
            self.assertEqual(self.env[key], str(Path(self.env["HOME"]) / suffix))
            if xdg:
                self.env[key] = ""
                self.env[f"XDG_{xdg}_HOME"] = str(self.root / "xdg space")
                self.resolve_directories()
                self.assertEqual(self.env[key], str(self.root / "xdg space/pack"))
            self.env[key] = str(self.root / "override space")
            self.resolve_directories()
            self.assertEqual(self.env[key], str(self.root / "override space"))

    def test_pack_directory_overrides(self):
        for prefix in ("XDG", "PACK"):
            with self.subTest(prefix=prefix):
                for kind, xdg in (
                    ("USER", "CONFIG"),
                    ("STATE", "STATE"),
                    ("CACHE", "CACHE"),
                ):
                    self.env[f"XDG_{xdg}_HOME"] = str(self.root / f"xdg-{kind}")
                    self.env.pop(f"PACK_{kind}_DIR", None)
                    if prefix == "PACK":
                        self.env[f"PACK_{kind}_DIR"] = str(self.root / f"explicit-{kind}")
                self.env["PACK_BIN_DIR"] = str(self.root / "explicit-bin")
                self.prepare_cache()
                for kind in ("USER", "STATE", "CACHE"):
                    expected = self.root / f"explicit-{kind}" if prefix == "PACK" else self.root / f"xdg-{kind}" / "pack"
                    self.assertEqual(self.env[f"PACK_{kind}_DIR"], str(expected))

    def rerun_names(self):
        """Re-run pack-state naming after an input change."""
        Path(self.env["GITHUB_OUTPUT"]).write_text("", encoding="utf-8")
        self.resolve_collections(self.env["COLLECTIONS"])
        self.run_script(step("get-upstream-matrix", "Name pack states")["run"])
        return self.values()["pack_state"]

    def test_cache_key_separates_inputs_and_database(self):
        original = self.name_states()["pack_state"]
        self.assertTrue(original.startswith("pack-state-v3-"))
        for key in ("HASH", "CONTAINER_TAG", "COMPILER_HASH"):
            old = self.env[key]
            self.env[key] = "different"
            self.assertNotEqual(self.rerun_names(), original, key)
            self.env[key] = old
        self.env["DB_CONTENT"] = "changed database"
        self.assertNotEqual(self.rerun_names(), original)
        self.env["COLLECTIONS"] = '["HEAD"]'
        head_key = self.rerun_names()
        self.assertNotEqual(head_key, original)
        self.env["UPSTREAM"] = "333333333"
        self.assertNotEqual(self.rerun_names(), head_key)
        self.env["UPSTREAM"] = ""
        self.assertEqual(self.rerun_names(), head_key)

    def test_switch_collection_is_literal(self):
        name = 'nightly"; touch injected; #'
        switch = step("build", "Switch collection")
        log = self.root / "pack-args"
        self.env.update(
            COMMAND=switch["with"]["command"].replace("${{ matrix.effective_collection }}", name),
            EFFECTIVE_COLLECTION=name,
            WORKING_DIRECTORY=str(self.project),
            PACK_LOG=str(log),
        )
        self.stub("pack", 'printf "%s\\0" "$@" > "$PACK_LOG"')
        self.run_script(self.retry_script())
        self.assertEqual(log.read_bytes().split(b"\0"), [b"switch", name.encode(), b""])
        self.assertFalse((self.project / "injected").exists())
        self.assertEqual(switch["env"]["EFFECTIVE_COLLECTION"], "${{ matrix.effective_collection }}")

    def test_restore_precedes_compiler_setup_and_reselects_collection(self):
        self.prepare_cache()
        switch = step("build", "Switch collection")
        self.assertEqual(
            switch["uses"],
            "$/.github/actions/retry-pack-command",
        )
        self.assertEqual(
            switch["with"]["command"],
            'pack switch "$EFFECTIVE_COLLECTION"',
        )
        self.assertEqual(switch["with"]["working-directory"], "${{ env.PROJECT_DIR }}")
        self.assertNotIn("run", switch)
        cache_step = step("build", "Compute cache key with pack state")
        self.assertNotIn("env", cache_step)
        self.assertNotIn("EFFECTIVE_COLLECTION", cache_step["run"])
        self.assertEqual(self.env["EFFECTIVE_COLLECTION"], "nightly-260102")
        steps = WORKFLOW["jobs"]["build"]["steps"]
        restore_index = steps.index(step("build", "Restore build cache"))
        for name in (
            "Switch to the bleeding edge compiler",
            "Switch collection",
            "Install dependencies",
        ):
            self.assertGreater(steps.index(step("build", name)), restore_index)
        load = step("build", "Load selected pack collection")
        self.assertGreater(steps.index(load), restore_index)
        self.assertLess(steps.index(load), steps.index(switch))
        self.assertEqual(load["with"]["effective_collection"], "${{ matrix.effective_collection }}")
        self.assertEqual(load["with"]["latest_tag"], "${{ needs.get-upstream-matrix.outputs.latest_tag }}")
        # An exact cache keeps the DB but may change the global collection.
        state = Path(self.env["PACK_STATE_DIR"])
        (state / "pack.toml").write_text('collection="wrong"', encoding="utf-8")
        database = state / "db/nightly-260102.toml"
        self.assertFalse((self.root / "pack-collection.toml").exists())
        marker = state / "install/compiler"
        marker.parent.mkdir(parents=True)
        marker.touch()
        (self.project / "pack.toml").write_text(CUSTOM, encoding="utf-8")
        self.stub(
            "pack",
            """
test -f "$PACK_STATE_DIR/install/compiler"
test "$1" = switch
test "$2" = nightly-260102
grep -q nightly-260102 "$PACK_STATE_DIR/db/$2.toml"
printf 'collection="%s"\n' "$2" > "$PACK_STATE_DIR/pack.toml"
""",
        )
        self.env["COMMAND"] = switch["with"]["command"]
        self.env["WORKING_DIRECTORY"] = str(self.project)
        self.run_script(self.retry_script())
        self.assertIn("nightly-260102 latest", database.read_text(encoding="utf-8"))
        self.assertIn("nightly-260102", (state / "pack.toml").read_text(encoding="utf-8"))
        self.assertEqual((self.project / "pack.toml").read_text(encoding="utf-8"), CUSTOM)

    def test_readme_documents_shared_cache_key(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        formula = "pack-state-v3-$CONTAINER_TAG-$OS-$CHEZ-$HASH-$COLLECTION-$effective_collection-$pack_hash[-$compiler_version][-$COMPILER_HASH]"
        self.assertIn(formula, readme)
        self.assertNotIn("build-state-v2", readme)
        self.assertIn("ubuntu-24.04", readme)
        self.assertIn("10.0.0", readme)
        self.assertIn("same string", readme)

    def test_pack_state_name_includes_os_and_chez(self):
        result = self.name_states()
        db = Path(self.env["PACK_STATE_DIR"]) / "db"
        latest = self.expected_state("latest", "nightly-260102", db / "nightly-260102.toml")
        head = self.expected_state("HEAD", "HEAD", db / "HEAD.toml", compiler_version="222222222")
        self.assertNotIn("24.04.1", latest)
        self.assertEqual(json.loads(result["pack_states"]), [latest, head])
        self.assertEqual(result["pack_state"], latest)
        self.assertEqual(
            json.loads(result["build_n_test_matrix"]),
            [
                {
                    "collection": "latest",
                    "state": latest,
                    "effective_collection": "nightly-260102",
                },
                {"collection": "HEAD", "state": head, "effective_collection": "HEAD"},
            ],
        )
        script = step("get-upstream-matrix", "Name pack states")["run"]
        self.assertIn('OS="${ID}-${VERSION_ID}"', script)
        self.assertIn("chezscheme --version 2>&1", script)
        bumped = self.name_states(chez="9.5.8", version_id="22.04")
        self.assertNotEqual(bumped["pack_state"], latest)
        self.assertIn("ubuntu-22.04-9.5.8-", bumped["pack_state"])


if __name__ == "__main__":
    unittest.main()

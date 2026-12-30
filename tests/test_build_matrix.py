"""Check compiler configuration and build matrix selection."""

import json
import unittest
from pathlib import Path

from workflow_helpers import CUSTOM, WORKFLOW, WorkflowTestCase, step


class BuildMatrixTests(WorkflowTestCase):
    """Check compiler configuration and build matrix selection."""

    def test_custom_compilers_filter_head(self):
        for config in (
            CUSTOM,
            '[idris2]\ncommit="abc"',
            '["idris2"]\nurl="fork" # comment',
        ):
            with self.subTest(config=config):
                result = self.name_states(config)
                self.assertEqual(json.loads(result["collections"]), ["latest"])
                db = Path(self.env["PACK_STATE_DIR"]) / "db"
                expected_state = self.expected_state("latest", "nightly-260102", db / "nightly-260102.toml")
                self.assertEqual(json.loads(result["pack_states"]), [expected_state])
                self.assertEqual(result["pack_state"], expected_state)
                self.assertEqual(
                    json.loads(result["build_n_test_matrix"]),
                    [
                        {
                            "collection": "latest",
                            "state": expected_state,
                            "effective_collection": "nightly-260102",
                        }
                    ],
                )

    def test_explicit_custom_collections(self):
        for requested in ('["latest","HEAD","nightly-example"]', '["HEAD"]'):
            self.env["PACK_COLLECTIONS"] = requested
            (self.project / "pack.toml").write_text(CUSTOM, encoding="utf-8")
            result = self.run_script(step("get-upstream-matrix", "Compute build collections")["run"], False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("HEAD", result.stderr)
        result = self.matrix(CUSTOM, '["nightly-example","latest"]')
        self.assertEqual(json.loads(result["collections"]), ["nightly-example", "latest"])

    def test_local_collection_pin(self):
        config = 'collection = "nightly-example" # project pin'
        for requested in ("[]", '["nightly-example"]'):
            result = self.matrix(config, requested)
            self.assertEqual(json.loads(result["collections"]), ["nightly-example"])
        for requested in ('["latest"]', '["nightly-example","HEAD"]'):
            self.env["PACK_COLLECTIONS"] = requested
            result = self.run_script(step("get-upstream-matrix", "Compute build collections")["run"], False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ambiguous input", result.stderr)
            self.assertIn(requested, result.stderr)
            self.assertIn("nightly-example", result.stderr)

    def test_ordinary_and_nested_config(self):
        (self.root / "pack.toml").write_text(CUSTOM, encoding="utf-8")
        for config in (None, '[packages.example]\ncollection="nightly-example"', "[idris2]\nextra-args=[]"):
            result = self.name_states(config)
            self.assertEqual(json.loads(result["collections"]), ["latest", "HEAD"])
            db = Path(self.env["PACK_STATE_DIR"]) / "db"
            latest = self.expected_state("latest", "nightly-260102", db / "nightly-260102.toml")
            head = self.expected_state("HEAD", "HEAD", db / "HEAD.toml", compiler_version="222222222")
            self.assertEqual(json.loads(result["pack_states"]), [latest, head])
            self.assertEqual(
                json.loads(result["build_n_test_matrix"]),
                [
                    {
                        "collection": "latest",
                        "state": latest,
                        "effective_collection": "nightly-260102",
                    },
                    {
                        "collection": "HEAD",
                        "state": head,
                        "effective_collection": "HEAD",
                    },
                ],
            )
        self.stub("git", 'echo "111111111abcdef refs/heads/main"')
        self.assertEqual(json.loads(self.matrix()["collections"]), ["latest"])
        self.assertEqual(json.loads(self.matrix(collections='["HEAD"]')["collections"]), ["HEAD"])

    def test_custom_does_not_query_upstream(self):
        self.stub("git", "exit 99")
        self.stub("idris2", "exit 99")
        self.matrix(CUSTOM)

    def test_collection_selection_uses_bash(self):
        script = step("get-upstream-matrix", "Compute build collections")["run"]
        self.assertIn("current=$(idris2 --version", script)
        self.assertNotIn("import subprocess", script)
        self.assertNotIn("python3", script)

    def test_compiler_section_and_quoted_values(self):
        config = """[packages.example]
url = "unrelated"
[ 'idris2' ] # custom compiler
url = 'https://example.com/compiler#fork' # comment
commit = "abc" # comment
[packages.other]
commit = "unrelated"
"""
        self.assertEqual(json.loads(self.matrix(config)["collections"]), ["latest"])
        self.assertEqual(
            json.loads(self.matrix('[packages.example]\nurl="unrelated"')["collections"]),
            ["latest", "HEAD"],
        )

    def test_full_toml_compiler_syntax(self):
        for config in (
            '[idris2]\ncommit="""abc"""',
            'idris2.commit="abc"',
            'idris2 = { commit = "abc" }',
            '[idris2]\n"commit"="abc"',
        ):
            self.assertEqual(json.loads(self.matrix(config)["collections"]), ["latest"])

    def test_duplicate_and_invalid_compiler_values_fail(self):
        for config in (
            '[idris2]\ncommit="abc"\ncommit="def"',
            '[idris2]\nurl="fork" trailing-junk',
        ):
            (self.project / "pack.toml").write_text(config, encoding="utf-8")
            result = self.run_script(step("get-upstream-matrix", "Compute build collections")["run"], False)
            self.assertNotEqual(result.returncode, 0)

    def test_collection_names_are_json_escaped(self):
        names = ['nightly-"quoted"', "nightly-\\backslash"]
        result = self.name_states(CUSTOM, json.dumps(names))
        self.assertEqual(json.loads(result["collections"]), names)
        db = Path(self.env["PACK_STATE_DIR"]) / "db"
        expected = [self.expected_state(name, name, db / f"{name}.toml") for name in names]
        self.assertEqual(json.loads(result["pack_states"]), expected)
        self.assertEqual(
            json.loads(result["build_n_test_matrix"]),
            [{"collection": name, "state": state, "effective_collection": name} for name, state in zip(names, expected, strict=True)],
        )

    def test_invalid_configuration_fails(self):
        for config in ("[idris2", "[idris2]\ncommit="):
            (self.project / "pack.toml").write_text(config, encoding="utf-8")
            result = self.run_script(step("get-upstream-matrix", "Compute build collections")["run"], False)
            self.assertNotEqual(result.returncode, 0)

    def test_explicit_collections_do_not_query_compilers(self):
        self.stub("git", "exit 99")
        self.stub("idris2", "exit 99")
        result = self.matrix(collections='["HEAD"]')
        self.assertEqual(json.loads(result["collections"]), ["HEAD"])

    def test_compiler_settings_are_not_passed_to_build(self):
        result = self.matrix(CUSTOM)
        for key in ("custom_compiler", "compiler"):
            self.assertNotIn(key, result)
            self.assertNotIn(key, WORKFLOW["jobs"]["get-upstream-matrix"]["outputs"])
        self.assertNotIn("CUSTOM_COMPILER", WORKFLOW["jobs"]["build"]["env"])

    def test_compiler_hash_uses_only_url_and_commit(self):
        original = self.matrix(CUSTOM)["compiler_hash"]
        self.assertRegex(original, r"^[0-9a-f]{16}$")
        self.assertEqual(self.matrix(CUSTOM + "bootstrap=true\n")["compiler_hash"], original)
        for old, new in (("spcfox", "other"), ("41b6", "51b6")):
            self.assertNotEqual(self.matrix(CUSTOM.replace(old, new))["compiler_hash"], original)
        self.assertEqual(self.matrix()["compiler_hash"], "")
        for config in ('[idris2]\nurl="fork"', '[idris2]\ncommit="abc"'):
            self.assertRegex(self.matrix(config)["compiler_hash"], r"^[0-9a-f]{16}$")

    def test_empty_state_matrix(self):
        self.seed_pack_db()
        self.write_os_release()
        self.stub("chezscheme", 'echo "Chez Scheme Version 10.0.0" >&2')
        self.resolve_collections("[]")
        self.run_script(step("get-upstream-matrix", "Name pack states")["run"])
        result = self.values()
        self.assertEqual(json.loads(result["build_n_test_matrix"]), [])
        self.assertEqual(json.loads(result["pack_states"]), [])
        self.assertEqual(result["pack_state"], "")

    def test_head_checks_existing_compiler(self):
        pin = step("build", "Pin bleeding-edge Idris2 commit")["run"]
        path = self.project / "pack.toml"
        for config, compatible in (
            ('idris2.commit = "latest:main"', True),
            ('[idris2]\nurl = "https://github.com/idris-lang/Idris2.git"\ncommit = "latest:main"', True),
            ('[idris2]\ncommit = "latest:other"', False),
            ('[idris2]\nurl = "fork"\ncommit = "latest:main"', False),
            ("[idris2]", False),
        ):
            with self.subTest(config=config):
                path.write_text(config, encoding="utf-8")
                if compatible:
                    self.assertEqual(json.loads(self.matrix(config, '["HEAD"]')["collections"]), ["HEAD"])
                result = self.run_script(pin, check=False)
                self.assertEqual(result.returncode == 0, compatible)
                self.assertEqual(path.read_text(encoding="utf-8"), config)


if __name__ == "__main__":
    unittest.main()

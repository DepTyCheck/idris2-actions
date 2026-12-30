"""Shared fixtures for running workflow steps in isolated projects."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/build-and-test.yml").read_text(encoding="utf-8"))
CUSTOM = """[idris2]
url = "https://github.com/spcfox/Idris2"
commit = "41b6b8904e6bc04e8103be424add995b7ae44143"
"""


def step(job, name):
    """Find a workflow step by its display name."""
    return next(s for s in WORKFLOW["jobs"][job]["steps"] if s.get("name") == name)


class WorkflowTestCase(unittest.TestCase):
    """Run workflow scripts with a temporary project and stub tools."""

    def setUp(self):
        # TestCase owns cleanup; the directory must outlive setUp.
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()  # pylint: disable=consider-using-with
        self.project = self.root / "nested"
        self.project.mkdir()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.env = dict(os.environ)
        for key in list(self.env):
            if key.startswith(("PACK_", "XDG_")):
                del self.env[key]
        self.env.update(
            HOME=str(self.root / "home"),
            PROJECT_DIR=str(self.project),
            BUILD_DIR="build",
            PACKAGE="example",
            HASH="sources",
            PACK_COLLECTIONS="[]",
            CURRENT="111111111",
            UPSTREAM="222222222",
            COLLECTION="latest",
            COMPILER_HASH="",
            CONTAINER_TAG="latest",
            CONTAINER_ID="container",
            RUNNER_TEMP=str(self.root),
            GITHUB_WORKSPACE=str(self.root),
            GITHUB_ENV=str(self.root / "env"),
            GITHUB_OUTPUT=str(self.root / "output"),
            PATH=f"{self.tools}:{os.environ['PATH']}",
        )
        self.stub("idris2", 'echo "Idris 2, version 0.8.0-111111111"')
        self.env["GITHUB_ACTION_PATH"] = str(ROOT / ".github/actions/effective-pack-collection")
        self.stub(
            "git",
            """
case "$1" in
  ls-remote)
    if [ "$2" = --tags ]; then
      echo "123 refs/tags/nightly-260102"
      echo "456 refs/tags/nightly-260101"
      echo "789 refs/tags/nightly-invalid"
    else
      echo "222222222abcdef refs/heads/main"
    fi ;;
  clone)
    test "$5" = --branch
    test "$7" = https://github.com/idris-community/idris2-pack-db
    mkdir "$8"
    echo "$6 ${DB_CONTENT:-latest}" > "$8/latest.toml"
    echo "$6 HEAD" > "$8/HEAD.toml" ;;
  *) exit 99 ;;
esac
""",
        )
        self.stub("pack", 'echo "unexpected pack command" >&2; exit 99')
        # macOS lacks sha256sum; the workflow itself runs on Linux.
        # GNU prefixes '\' when a filename contains a backslash or newline.
        if not shutil.which("sha256sum"):
            self.stub(
                "sha256sum",
                r"""
if [ "$#" -eq 0 ]; then
  exec shasum -a 256
fi
escaped=0
for arg in "$@"; do
  case "$arg" in
    *\\*|*$'\n'*) escaped=1 ;;
  esac
done
if [ "$escaped" -eq 1 ]; then
  shasum -a 256 "$@" | awk '{print "\\" $0}'
else
  exec shasum -a 256 "$@"
fi
""",
            )
        if not Path("/etc/os-release").exists():
            self.stub(
                "cat",
                'if [ "$1" = /etc/os-release ]; then echo "ID=debian"; else exec /bin/cat "$@"; fi',
            )

    def stub(self, name, body):
        """Write a stub executable on the test PATH."""
        path = self.tools / name
        path.write_text(f"#!/bin/bash\nset -euo pipefail\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def run_script(self, script, check=True):
        """Execute a workflow snippet using the temporary project."""
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script],
            cwd=self.project,
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def values(self, name="GITHUB_OUTPUT"):
        """Read the key/value entries emitted by a workflow snippet."""
        return dict(line.split("=", 1) for line in Path(self.env[name]).read_text(encoding="utf-8").splitlines() if "=" in line and "<<" not in line)

    def matrix(self, config=None, collections="[]"):
        """Run matrix selection with local configuration and collection inputs."""
        path = self.project / "pack.toml"
        if config is not None:
            path.write_text(config, encoding="utf-8")
        elif path.exists():
            path.unlink()
        self.env["PACK_COLLECTIONS"] = collections
        self.run_script(step("get-upstream-matrix", "Compute build collections")["run"])
        return self.values()

    def write_os_release(self, version_id="24.04"):
        """Fixture os-release. The suite runs on machines without /etc/os-release."""
        path = self.root / "os-release"
        path.write_text(
            f'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="{version_id}"\nVERSION="24.04.1 LTS (Noble Numbat)"\nID=ubuntu\n',
            encoding="utf-8",
        )
        self.env["OS_RELEASE"] = str(path)

    def seed_pack_db(self, extra_collections=()):
        """Resolve pack dirs and create the DB files the name step hashes."""
        self.resolve_directories()
        self.env.update(self.values("GITHUB_ENV"))
        db = Path(self.env["PACK_STATE_DIR"]) / "db"
        db.mkdir(parents=True, exist_ok=True)
        for collection in extra_collections:
            path = db / f"{collection}.toml"
            if not path.exists():
                path.write_text('[idris2]\ncommit="database-compiler"\n', encoding="utf-8")
        return db

    def expected_state(self, collection, effective, pack_db, compiler_version=""):
        """The shared pack-state-v3 string for one collection."""
        digest = hashlib.sha256(pack_db.read_bytes()).hexdigest()[:16]
        suffix = f"-{compiler_version}" if compiler_version else ""
        if self.env.get("COMPILER_HASH"):
            suffix += f"-{self.env['COMPILER_HASH']}"
        return (
            f"pack-state-v3-{self.env['CONTAINER_TAG']}-ubuntu-{self.env.get('OS_VERSION_ID', '24.04')}-"
            f"{self.env.get('CHEZ_VERSION', '10.0.0')}-{self.env['HASH']}-"
            f"{collection}-{effective}-{digest}{suffix}"
        )

    def name_states(self, config=None, collections="[]", chez="10.0.0", version_id="24.04"):
        """Run collection selection and the pack-state naming step."""
        result = self.matrix(config, collections)
        self.env["COLLECTIONS"] = result["collections"]
        self.env["COMPILER_HASH"] = result["compiler_hash"]
        self.env["UPSTREAM"] = result["upstream"]
        self.env["OS_VERSION_ID"] = version_id
        self.env["CHEZ_VERSION"] = chez
        self.write_os_release(version_id)
        self.stub("chezscheme", f'echo "Chez Scheme Version {chez}" >&2')
        extras = [name for name in json.loads(result["collections"]) if name != "latest"]
        self.seed_pack_db(extras)
        Path(self.env["GITHUB_OUTPUT"]).write_text("", encoding="utf-8")
        self.resolve_collections(self.env["COLLECTIONS"])
        self.run_script(step("get-upstream-matrix", "Name pack states")["run"])
        result.update(self.values())
        return result

    def resolve_collections(self, collections):
        """Run batch resolution and retain its output for naming."""
        action = yaml.safe_load((ROOT / ".github/actions/effective-pack-collection/action.yml").read_text(encoding="utf-8"))
        self.env.update(COLLECTIONS=collections, EFFECTIVE_COLLECTION="", LATEST_TAG="")
        self.run_script(action["runs"]["steps"][0]["run"])
        result = self.values()["resolved_collections"]
        self.env["RESOLVED_COLLECTIONS"] = result
        return json.loads(result)

    def resolve_directories(self):
        """Run shared directory resolution and export its environment."""
        action = yaml.safe_load((ROOT / ".github/actions/resolve-pack-directories/action.yml").read_text(encoding="utf-8"))
        self.run_script(action["runs"]["steps"][0]["run"])
        self.env.update(self.values("GITHUB_ENV"))

    def retry_script(self):
        """Load the retry action's shell."""
        action = yaml.safe_load((ROOT / ".github/actions/retry-pack-command/action.yml").read_text(encoding="utf-8"))
        return action["runs"]["steps"][0]["run"]

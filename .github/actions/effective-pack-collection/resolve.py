"""Resolve the pack matrix or load one collection selected by the matrix job."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "https://github.com/idris-community/idris2-pack-db"
NIGHTLY = re.compile(r"nightly-[0-9]{6}")


def latest_nightly():
    """Nightly tags use YYMMDD, so the largest name is the newest."""
    refs = subprocess.check_output(["git", "ls-remote", "--tags", "--refs", REPO, "refs/tags/nightly-*"], text=True)
    tags = []
    for line in refs.splitlines():
        _, ref = line.split()
        tag = ref.removeprefix("refs/tags/")
        if NIGHTLY.fullmatch(tag):
            tags.append(tag)
    if not tags:
        raise ValueError(f"No nightly tags found in {REPO}")
    return max(tags)


def validate_name(name):
    """Collection names must be safe to use as single filenames."""
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or not name.isprintable():
        raise ValueError(f"Invalid pack collection: {name!r}")


def load_collection(name, latest, db, checkouts):
    """Copy a tagged database, or use an existing local collection."""
    target = db / f"{name}.toml"
    if name == "HEAD":
        if not NIGHTLY.fullmatch(latest):
            raise ValueError("HEAD requires a nightly tag from the matrix job")
        tag = latest
        source = "HEAD.toml"
    elif NIGHTLY.fullmatch(name):
        tag = name
        source = "latest.toml"
    else:
        if not target.is_file():
            raise ValueError(f"Collection DB unavailable: {target}")
        return target

    # latest and HEAD share the same checkout.
    checkout = checkouts / tag
    if not checkout.exists():
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", tag, REPO, checkout], check=True)
    shutil.copyfile(checkout / source, target)
    return target


def resolve_matrix(db, checkouts):
    """Pick the nightly once and hash the database used by each build."""
    names = json.loads(os.environ["COLLECTIONS"])
    if not isinstance(names, list):
        raise TypeError("Expected a JSON array of pack collections")
    for name in names:
        validate_name(name)

    latest = ""
    if "latest" in names or "HEAD" in names:
        latest = latest_nightly()

    rows = []
    for name in names:
        effective = latest if name == "latest" else name
        path = load_collection(effective, latest, db, checkouts)
        rows.append(
            {
                "collection": name,
                "effective_collection": effective,
                "pack_collection_db": str(path),
                "pack_hash": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
            }
        )

    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"latest_tag={latest}", file=output)
        print(f"resolved_collections={json.dumps(rows)}", file=output)


def main():
    """Reuse the matrix selection when loading the DB after cache restore."""
    state = os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state"
    db = Path(os.getenv("PACK_STATE_DIR") or Path(state) / "pack") / "db"
    db.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        effective = os.getenv("EFFECTIVE_COLLECTION")
        if effective:
            validate_name(effective)
            load_collection(effective, os.environ["LATEST_TAG"], db, Path(temp))
        else:
            resolve_matrix(db, Path(temp))


if __name__ == "__main__":
    try:
        main()
    except (TypeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"error: {error}")

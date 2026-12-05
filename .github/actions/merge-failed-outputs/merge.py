"""Combine per-job outputs.zip files into a single checkout-relative ZIP."""

import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path


def validate(entry):
    """Accept only regular, checkout-relative expected files."""
    parts = entry.filename.split("/")
    kind = stat.S_IFMT(entry.external_attr >> 16)
    if (
        parts[-1] != "expected"
        or any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts)
        or "\\" in entry.filename
        or ":" in entry.filename
        or kind not in (0, stat.S_IFREG)
    ):
        raise ValueError(f"Invalid golden output entry: {entry.filename!r}")


def identical(first, second):
    """Compare contents without loading the complete files into memory."""
    while True:
        chunk = first.read(65536)
        if chunk != second.read(65536):
            return False
        if not chunk:
            return True


def merge_producer(producer, merged, owners, directories):
    """Merge one job’s files, checking them against paths from earlier jobs."""
    with zipfile.ZipFile(producer / "outputs.zip") as archive:
        for entry in archive.infolist():
            validate(entry)
            name = entry.filename
            if name in directories:
                raise ValueError(f"File/directory conflict at {name}: {directories[name]} and {producer.name}")
            for parent in Path(name).parents:
                prefix = parent.as_posix()
                if prefix in owners:
                    raise ValueError(f"File/directory conflict at {prefix}: {owners[prefix]} and {producer.name}")
                directories[prefix] = producer.name
            with archive.open(entry) as source:
                if name in owners:
                    with merged.open(name) as previous:
                        if not identical(source, previous):
                            raise ValueError(f"Conflicting {name}: {owners[name]} and {producer.name}")
                else:
                    with merged.open(name, "w", force_zip64=True) as target:
                        shutil.copyfileobj(source, target)
                    owners[name] = producer.name


def merge(inputs, output):
    """Publish a ZIP only after every downloaded producer has been checked."""
    single = inputs / "outputs.zip"
    producers = [inputs] if single.is_file() else sorted(inputs.iterdir())
    if not producers:
        return
    owners = {}
    directories = {}
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staging = Path(temp) / output.name
        with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED) as merged:
            for producer in producers:
                merge_producer(producer, merged, owners, directories)
        if owners:
            staging.replace(output)


if __name__ == "__main__":
    merge(Path(sys.argv[1]), Path(sys.argv[2]))

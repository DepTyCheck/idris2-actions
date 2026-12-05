"""Append failed golden cases to a GitHub step summary."""

import os
import re
import shutil
import sys
import tempfile
import tomllib
import uuid
import zipfile
from collections import deque
from html import escape
from pathlib import Path

LIMIT = 1024 * 1024
TRUNCATED = "\n[output truncated]"


def golden_root(workspace):
    """Resolve the selected local package's test IPKG relative to its pack.toml."""
    if os.environ["TEST_ROOT"]:
        return workspace / os.environ["TEST_ROOT"]
    working_dir = Path.cwd()
    fallback = working_dir / "tests"
    for directory in (working_dir, *working_dir.parents):
        if directory != workspace and workspace not in directory.parents:
            break
        config = directory / "pack.toml"
        if not config.is_file():
            continue
        try:
            with config.open("rb") as stream:
                packages = tomllib.load(stream).get("custom", {}).get("all", {})
            entry = packages.get(os.environ["PACKAGE"])
            if entry is None:
                continue
            if entry.get("type") == "local" and entry.get("test"):
                return (directory / entry["path"] / Path(entry["test"]).parent).resolve()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            print(f"Could not infer golden test root from {config}: {error}", file=sys.stderr)
        break
    return fallback


ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")


def pack_output(log, budget):
    """Read the plain failure log up to the largest prefix the summary can hold."""
    parts = []
    remaining = budget + 1
    with log.open(errors="replace") as stream:
        for line in stream:
            part = ANSI_COLOR.sub("", line)[:remaining]
            parts.append(part)
            remaining -= len(part)
            if remaining == 0:
                break
    return "".join(parts)


def parse_log(log):
    """Recognize the runner footer and stop after the declared number of failures."""
    cases = []
    tail = deque(maxlen=20)
    remaining = 0
    count = 0
    expected = 0
    with log.open(errors="replace") as stream:
        for line in stream:
            line = ANSI_COLOR.sub("", line.rstrip("\r\n"))
            tail.append(line[-2048:])
            if remaining and line and not line.startswith("[ fatal ]"):
                cases.append(line)
                remaining -= 1
                continue
            remaining = 0
            if line == "Failing tests:" and count > 0:
                cases.clear()
                expected = remaining = count
            match = re.fullmatch(r"(\d+)/(\d+) tests successful", line)
            count = int(match[2]) - int(match[1]) if match else 0
    return cases, expected, "\n".join(tail)


def literal(text, budget):
    """Fit escaped UTF-8 text without cutting a character or HTML entity."""
    content = escape(text, quote=False).encode()
    if len(content) <= budget:
        return content
    prefix = content[: budget - len(TRUNCATED)].decode(errors="ignore")
    if prefix.rfind("&") > prefix.rfind(";"):
        prefix = prefix[: prefix.rfind("&")]
    return prefix.encode() + TRUNCATED.encode()


def checked_output(output, root, workspace):
    """Resolve a regular output file within the checkout and case root."""
    root = root.resolve()
    target = output.resolve()
    if (root != workspace and workspace not in root.parents) or root not in target.parents or not target.is_file():
        raise ValueError(f"Unavailable output: {output}")
    return target


def collect_outputs(cases, root, workspace):
    """Package observed bytes independently of the summary's display budget."""
    files = {}
    for case in cases:
        output = root / case / "output"
        try:
            if Path(case).is_absolute() or ".." in output.parts:
                raise ValueError(f"Invalid case: {case}")
            name = output.relative_to(workspace).with_name("expected")
            files[name] = checked_output(output, root, workspace)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Skipping {output}: {error}", file=sys.stderr)
    if not files:
        return
    directory = Path(tempfile.mkdtemp(prefix="golden-", dir=os.environ["RUNNER_TEMP"]))
    payload = directory / "outputs.zip"
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, source in files.items():
            try:
                stream = source.open("rb")
            except OSError as error:
                print(f"Skipping {source}: {error}", file=sys.stderr)
                continue
            with stream, archive.open(name.as_posix(), "w", force_zip64=True) as target:
                shutil.copyfileobj(stream, target)
        if not archive.namelist():
            return
    label = re.sub(r"[^a-zA-Z0-9._-]", "-", os.environ.get("PRODUCER", "test"))[:100]
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print(f"payload={payload}", file=stream)
        print(f"producer={label}-{uuid.uuid4().hex}", file=stream)


def case_output(output, root, workspace, budget):
    """Read only regular output files inside the configured checkout and case root."""
    unavailable = b"Output file unavailable."
    try:
        target = checked_output(output, root, workspace)
        with target.open("rb") as stream:
            data = stream.read(budget + 1)
        return data.decode("utf-8", errors="replace").encode()
    except (OSError, ValueError, RuntimeError):
        return unavailable


def fenced_output(body, allowance):
    """Fit a literal Idris block, including any extra delimiter bytes."""

    def delimiter(text):
        runs = re.finditer(rb"^ {0,3}(`{3,})", text, re.MULTILINE)
        return b"`" * (1 + max((len(run[1]) for run in runs), default=2))

    fence = delimiter(body)
    room = allowance - 2 * (len(fence) - 3)
    if len(body) > room:
        body = body[: max(0, room - len(TRUNCATED))].decode(errors="ignore").encode() + TRUNCATED.encode()
        fence = delimiter(body)
    newline = b"" if body.endswith(b"\n") else b"\n"
    return fence + b"idris\n" + body + newline + fence + b"\n\n"


def write_cases(summary, budget, cases, root, workspace):
    """Reserve each case's path and diagnostic before spending space on output."""
    entries = []
    reserve = len(b"Output file unavailable.")
    for case in cases:
        output = root / case / "output"
        if Path(case).is_absolute() or ".." in output.parts or workspace not in output.parents:
            label = "Invalid golden case path"
            output = None
        else:
            label = escape(str(output.relative_to(workspace)))
        prefix = f"<code>{label}</code>\n\n".encode()
        if entries:
            prefix = b"---\n\n" + prefix
        # Reserve a minimal fenced block and newline for each remaining case.
        cost = len(prefix) + len(b"```idris\n\n```\n\n") + reserve
        if cost + 80 > budget:
            break
        budget -= cost
        entries.append((prefix, output))
    for prefix, output in entries:
        allowance = budget + reserve - 80
        body = case_output(output, root, workspace, allowance) if output else b"Output file unavailable."
        block = fenced_output(body, allowance)
        summary.write(prefix + block)
        budget += reserve + len(b"```idris\n\n```\n\n") - len(block)
    if len(entries) < len(cases):
        summary.write(f"Summary truncated. {len(cases) - len(entries)} more failed cases.\n".encode())


def write_pack_output(summary, log, budget):
    """Write the full Pack diagnostic within the remaining summary budget."""
    prefix = b"Pack output\n\n<pre>"
    suffix = b"</pre>\n"
    room = budget - len(prefix) - len(suffix)
    summary.write(prefix + literal(pack_output(log, room), room) + suffix)


def main():
    """Append a failure report within the step's remaining summary budget."""
    log, status = sys.argv[1:]
    cases, expected, tail = parse_log(Path(log))
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    if cases and os.environ.get("UPLOAD_OUTPUTS") == "true":
        try:
            collect_outputs(cases, golden_root(workspace), workspace)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"::warning::Could not collect failed golden outputs: {error}", file=sys.stderr)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("ab") as summary:
        heading = f"\n## Pack test failed (exit {status})\n\n".encode()
        budget = LIMIT - summary.tell() - len(heading)
        if budget < 100:
            return
        summary.write(heading)
        if len(cases) < expected:
            note = f"Golden runner listed {len(cases)} of {expected} failed cases.\n\n".encode()
            summary.write(note)
            budget -= len(note)
        if not expected:
            write_pack_output(summary, Path(log), budget)
        elif len(cases) < expected:
            tail_budget = min(8192, budget // 2) if cases else budget
            diagnostic = b"Log tail\n\n<pre>" + literal(tail, max(len(TRUNCATED), tail_budget - 32)) + b"</pre>\n"
            summary.write(diagnostic)
            budget -= len(diagnostic)
        if cases:
            write_cases(summary, budget, cases, golden_root(workspace), workspace)


if __name__ == "__main__":
    main()

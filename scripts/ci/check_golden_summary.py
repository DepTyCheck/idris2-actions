"""Verify what a caller sees after running each real Pack fixture."""

import os
from pathlib import Path


def main():
    """Check the test outcome, the executed case and the rendered summary."""
    scenario = os.environ["SCENARIO"]
    assert os.environ["ACTUAL_OUTCOME"] == os.environ["EXPECTED_OUTCOME"], scenario
    summary = Path(os.environ["SUMMARY_CAPTURE"]).read_text(encoding="utf-8")
    log = (Path(os.environ["RUNNER_TEMP"]) / "summary-pack.log").read_text(encoding="utf-8")
    fixture = Path("test_projects/golden_summary") / scenario
    if scenario.startswith("plain-"):
        assert f"{scenario} executed" in log, log
    if scenario.endswith("-pass"):
        assert not summary, summary
        if scenario == "golden-pass":
            case = fixture / "runner/cases/first"
            assert (case / "output").read_bytes() == (case / "expected").read_bytes()
        return

    heading, body = summary.strip().split("\n\n", 1)
    assert heading == "## Pack test failed (exit 1)", heading
    if scenario == "plain-fail":
        assert body.startswith("Pack output\n"), body
        assert "plain-fail executed" in body, body
        return

    # Compare complete entries, including the line common to expected and actual.
    # The golden runner may report concurrently executed cases in either order.
    if scenario == "golden-override":
        directories = [fixture / "fixtures/cases/first"]
    else:
        directories = [fixture / "runner/cases" / case for case in ("first", "second")]
    entries = []
    for case in directories:
        output = case / "output"
        actual = output.read_text(encoding="utf-8")
        assert actual == f"{scenario} {case.name} actual\nshared line\n", actual
        entries.append(f"<code>{output}</code>\n\n```idris\n{actual}```")
    assert sorted(body.split("\n\n---\n\n")) == sorted(entries), body


if __name__ == "__main__":
    main()

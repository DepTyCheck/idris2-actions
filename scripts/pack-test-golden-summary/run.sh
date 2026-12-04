#!/usr/bin/env bash
set -eu
script_dir=$(cd "$(dirname "$0")" && pwd)
cd "$GITHUB_WORKSPACE/$WORKING_DIRECTORY"
log=$(mktemp)
trap 'rm -f "$log"' EXIT

args=(test "$PACKAGE")
if [[ -n $TEST_FILTER ]]; then
	args+=("$TEST_FILTER")
fi
set +e
pack "${args[@]}" 2>&1 | tee "$log"
status=${PIPESTATUS[0]}
if ((status == 0)); then
	exit 0
fi
python3 "$script_dir/report.py" "$log" "$status" || echo "::warning::Could not write golden test summary"
exit "$status"

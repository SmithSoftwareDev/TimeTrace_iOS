#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Run the complete portable suite separately before invoking this native gate.
set -euo pipefail
umask 077
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "$(uname -s)" != Darwin ]]; then
    echo "Native iOS validation requires macOS with Xcode 16+ and an iPhone simulator." >&2
    exit 2
fi
for tool in xcodebuild xcrun python3; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 2; }
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || {
    echo "Python 3.9 or newer required." >&2
    exit 2
}

output="${TIMETRACE_OUTPUT_DIR:-"$PWD/artifacts/native-$(date -u +%Y%m%dT%H%M%SZ)-$$"}"
# A fresh directory prevents prior evidence from satisfying this run.
mkdir -p "$(dirname "$output")"
mkdir "$output"
output="$(cd "$output" && pwd)"
private="$output/private"
mkdir "$private" "$output/evidence"
# Only fixed diagnostics go to the console. Tool output may include personal
# device names, identifiers, paths, test payloads or compiler diagnostics.
exec 3>&1 >"$private/handoff.log" 2>&1
trap 'status=$?; if (( status != 0 )); then echo "Validation failed. Inspect private diagnostics." >&3; fi' EXIT
date -u
sw_vers
xcode-select -p
xcode_version="$(xcodebuild -version)"
echo "$xcode_version"
xcrun --version
python3 --version
if git rev-parse --verify HEAD; then
    git status --porcelain=v1 --branch
else
    echo "Source revision unavailable"
fi
[[ "$xcode_version" =~ Xcode[[:space:]]+([0-9]+) ]] || exit 2
(( BASH_REMATCH[1] >= 16 )) || exit 2

project=TimeTrace.xcodeproj
scheme=TimeTrace
xcodebuild -project "$project" -list -json > "$private/project-list.json"
python3 - "$private/project-list.json" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as listing:
    project = json.load(listing)["project"]
if "TimeTrace" not in project["schemes"] or not {"TimeTrace", "TimeTraceTests"} <= set(project["targets"]):
    raise SystemExit("Project is missing the expected scheme or targets")
PY
xcodebuild -project "$project" -scheme "$scheme" -showdestinations \
    > "$private/destinations.txt" 2>&1
simulator="$(python3 scripts/ci_gate.py select "$private/destinations.txt" \
    --requested "${TIMETRACE_SIMULATOR_ID:-}")"
echo "Selected simulator: $simulator"
result="$private/TimeTrace.xcresult"
if xcodebuild -project "$project" -scheme "$scheme" -configuration Debug \
    -destination "platform=iOS Simulator,id=$simulator" -destination-timeout 180 \
    -derivedDataPath "$private/DerivedData" -resultBundlePath "$result" \
    -parallel-testing-enabled NO test 2>&1 | tee "$private/xcodebuild-test.log"; then
    status=0
else
    status=$?
fi
echo "xcodebuild status: $status"
# Preserve diagnostics on failed builds. Never mask the original build failure.
extraction_failed=0
if [[ -d "$result" ]]; then
    xcrun xcresulttool get test-results summary --path "$result" \
        > "$private/test-summary.json" || extraction_failed=1
    xcrun xcresulttool get test-results tests --path "$result" \
        > "$private/test-tree.json" || extraction_failed=1
fi
if (( status != 0 )); then
    echo "FAIL: native build/test command failed" >&3
    exit "$status"
fi
if (( extraction_failed )) || [[ ! -s "$private/test-tree.json" || ! -s "$private/test-summary.json" ]]; then
    echo "FAIL: no XCTest result evidence or incomplete extraction" >&3
    exit 1
fi
python3 scripts/ci_gate.py verify --tree "$private/test-tree.json" \
    --summary "$private/test-summary.json" --tests Tests \
    --report "$output/evidence/validation.json"
echo "Simulator validation passed. See the sanitized report." >&3

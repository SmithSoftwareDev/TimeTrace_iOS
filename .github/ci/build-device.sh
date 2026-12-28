#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Build only the exact qualified development revision for a physical iPhone.
# Run on a controlled Mac; does not sign, install, upload, or release anything.
set -euo pipefail
umask 077

SOURCE_COMMIT=b590770387540d08d11788516becf9c9590cfeda
SOURCE_TREE=d2b5554fdd7bf8b5e2fba955a6dd53c4916c8b47
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ $# != 2 ]]; then
  echo 'Usage: build-device.sh /path/to/exact-source /path/to/new-output-dir' >&2
  exit 2
fi
command -v xcodebuild >/dev/null || { echo 'A macOS Xcode toolchain is required.' >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { echo 'This is a macOS-only build.' >&2; exit 2; }
SOURCE="$(cd -- "$1" && pwd -P)"
OUTPUT="$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$2")"
case "$OUTPUT/" in "$SOURCE/"*) echo 'Output must be outside the source checkout.' >&2; exit 2;; esac
[[ ! -e "$OUTPUT" ]] || { echo 'Output path must not exist.' >&2; exit 2; }
[[ "$(git -C "$SOURCE" rev-parse HEAD)" == "$SOURCE_COMMIT" ]]
[[ "$(git -C "$SOURCE" rev-parse 'HEAD^{tree}')" == "$SOURCE_TREE" ]]
[[ -z "$(git -C "$SOURCE" status --porcelain --untracked-files=all --ignored)" ]]
mkdir -p "$OUTPUT/private" "$OUTPUT/package"
XCODE_VERSION="$(xcodebuild -version)"
SDK_VERSION="$(xcrun --sdk iphoneos --show-sdk-version)"
python3 "$SCRIPT_DIR/device_package.py" preflight "$XCODE_VERSION" "$SDK_VERSION"
printf 'Device build toolchain: %s; iPhoneOS SDK %s\n' "$(printf '%s' "$XCODE_VERSION" | tr '\n' ' ')" "$SDK_VERSION"
cd "$SOURCE"
if ! xcodebuild -project TimeTrace.xcodeproj -scheme TimeTrace \
  -configuration Release -sdk iphoneos -destination 'generic/platform=iOS' \
  -derivedDataPath "$OUTPUT/private/DerivedData" \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO SWIFT_TREAT_WARNINGS_AS_ERRORS=YES GCC_TREAT_WARNINGS_AS_ERRORS=YES build \
  > "$OUTPUT/private/xcodebuild.log" 2>&1; then
  echo 'Device build failed. Raw diagnostic retained only in private/.' >&2
  exit 1
fi
[[ -z "$(git status --porcelain --untracked-files=all --ignored)" ]]
APP="$OUTPUT/private/DerivedData/Build/Products/Release-iphoneos/TimeTrace.app"
[[ -d "$APP" ]]
# No provisioning, no app signature, and no production signing.
if codesign -d --verbose=4 "$APP" > "$OUTPUT/private/codesign.log" 2>&1; then
  echo 'Unexpected code signature: refusing to package.' >&2
  exit 1
fi
grep -qi 'not signed at all' "$OUTPUT/private/codesign.log" || {
  echo 'Unsigned status could not be established.' >&2; exit 1;
}
python3 "$SCRIPT_DIR/device_package.py" pack "$SOURCE" "$APP" "$OUTPUT/package" \
  "$XCODE_VERSION" "$SDK_VERSION" "$SCRIPT_DIR/build-device.sh"
python3 "$SCRIPT_DIR/device_package.py" verify "$OUTPUT/package"

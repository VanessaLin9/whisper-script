#!/usr/bin/env bash
# Real native PCM conversion tests; no microphone, system capture, or TCC prompt.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ "$(uname -s)" != Darwin ] || ! command -v xcrun >/dev/null 2>&1; then
    echo "Skipping native recorder tests (macOS and Command Line Tools required)"
    exit 0
fi
TEST_TMP="$(mktemp -d "${TMPDIR:-/tmp}/meeting-desk-recorder-tests.XXXXXX")"
trap 'rm -rf "$TEST_TMP"' EXIT
mkdir -p "$TEST_TMP/swift-cache"
xcrun swiftc -parse-as-library -swift-version 5 -D RECORDER_TESTS \
    -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$TEST_TMP/swift-cache" \
    "$ROOT/native/recorder/MeetingRecorder.swift" "$ROOT/tests/recorder_audio.swift" \
    -o "$TEST_TMP/audio-tests"
"$TEST_TMP/audio-tests"

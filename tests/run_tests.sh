#!/usr/bin/env bash
# Run offline regression tests (no network, mic, real models, clipboard, or Finder).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

chmod +x tests/fake_bin/ffmpeg tests/fake_bin/whisper-cli \
    tests/test_shell_workflows.sh tests/run_tests.sh \
    scripts/*.sh scripts/lib/common.sh 2>/dev/null || true

echo "Running offline whisper-script regression tests..."
PYTHONPATH="$ROOT" python3 tests/test_repo_hygiene.py -v
PYTHONPATH="$ROOT" python3 tests/test_doc_links.py -v
PYTHONPATH="$ROOT" python3 tests/test_windows_build.py -v
PYTHONPATH="$ROOT" python3 tests/test_migrate_prompt_sources.py -v
PYTHONPATH="$ROOT" python3 tests/test_prompt_profiles.py -v
PYTHONPATH="$ROOT" python3 tests/test_prompt_transfer.py -v
PYTHONPATH="$ROOT" python3 tests/test_sync_prompt_notes.py -v
PYTHONPATH="$ROOT" python3 tests/test_meeting_pipeline.py -v
PYTHONPATH="$ROOT" python3 tests/test_platform_support.py -v
PYTHONPATH="$ROOT" python3 tests/test_packaging.py -v
PYTHONPATH="$ROOT" python3 tests/test_env_loader.py -v
PYTHONPATH="$ROOT" python3 tests/test_organize_recording.py -v
PYTHONPATH="$ROOT" python3 tests/test_prepare_capture.py -v
PYTHONPATH="$ROOT" python3 tests/test_recording_sources.py -v
PYTHONPATH="$ROOT" python3 tests/test_output_manager.py -v
PYTHONPATH="$ROOT" python3 tests/test_cancellation.py -v
PYTHONPATH="$ROOT" python3 tests/test_drive_downloader.py -v
PYTHONPATH="$ROOT" python3 tests/test_drive_workflow.py -v
PYTHONPATH="$ROOT" python3 tests/test_drive_workflow_cli.py -v
PYTHONPATH="$ROOT" python3 tests/test_transcription_core.py -v
PYTHONPATH="$ROOT" python3 tests/test_error_log.py -v
PYTHONPATH="$ROOT" python3 tests/test_windows_whisper_paths.py -v
PYTHONPATH="$ROOT" python3 tests/test_transcription_cli.py -v
PYTHONPATH="$ROOT" python3 tests/test_workflow_cli.py -v
PYTHONPATH="$ROOT" python3 tests/test_subprocess_runner.py -v
PYTHONPATH="$ROOT" python3 tests/test_threads_progress.py -v
PYTHONPATH="$ROOT" python3 tests/test_transcript_preparer.py -v
PYTHONPATH="$ROOT" python3 tests/test_backend_cancellation_07_2.py -v
PYTHONPATH="$ROOT" python3 tests/test_llm_jobs.py -v
PYTHONPATH="$ROOT" python3 tests/test_desktop_service.py -v
PYTHONPATH="$ROOT" python3 tests/test_mcp_server.py -v
PYTHONPATH="$ROOT" python3 tests/test_mcp_transcription.py -v
PYTHONPATH="$ROOT" python3 tests/test_web_ui.py -v
PYTHONPATH="$ROOT" python3 tests/test_model_download.py -v
PYTHONPATH="$ROOT" python3 tests/test_install_mac.py -v
PYTHONPATH="$ROOT" python3 tests/test_cuda_accelerator.py -v
bash tests/test_recorder_audio.sh
bash tests/test_shell_workflows.sh
bash tests/test_transcribe_english_wrapper.sh
if [ "$(uname -s)" = "Darwin" ]; then
    echo "Checking Mac meeting action stages..."
    STAGE_BIN="$ROOT/.local/desktop-stage-actions"
    mkdir -p "$ROOT/.local/swift-cache"
    xcrun swiftc -parse-as-library -swift-version 5 -D DESKTOP_UI_TEST \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/desktop/MeetingDesk.swift" "$ROOT/tests/desktop_stage_actions.swift" \
      -o "$STAGE_BIN"
    "$STAGE_BIN"
    echo "Checking Mac collapsible sidebar..."
    SIDEBAR_BIN="$ROOT/.local/desktop-sidebar"
    xcrun swiftc -parse-as-library -swift-version 5 -D DESKTOP_UI_TEST \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/desktop/MeetingDesk.swift" "$ROOT/tests/desktop_sidebar.swift" \
      -o "$SIDEBAR_BIN"
    "$SIDEBAR_BIN"
    echo "Checking Mac import result presentation..."
    IMPORT_BIN="$ROOT/.local/desktop-import-results"
    xcrun swiftc -parse-as-library -swift-version 5 -D DESKTOP_UI_TEST \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/desktop/MeetingDesk.swift" "$ROOT/tests/desktop_import_results.swift" \
      -o "$IMPORT_BIN"
    "$IMPORT_BIN"
    echo "Checking Mac meeting notes Markdown parser..."
    NOTES_BIN="$ROOT/.local/desktop-notes-markdown"
    xcrun swiftc -parse-as-library -swift-version 5 \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/tests/desktop_notes_markdown.swift" \
      -o "$NOTES_BIN"
    "$NOTES_BIN"
    echo "Checking Mac transcription progress rules..."
    PROGRESS_BIN="$ROOT/.local/desktop-transcription-progress"
    xcrun swiftc -parse-as-library -swift-version 5 -D DESKTOP_UI_TEST \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/desktop/MeetingDesk.swift" "$ROOT/tests/desktop_transcription_progress.swift" \
      -o "$PROGRESS_BIN"
    "$PROGRESS_BIN"
    echo "Checking Mac long transcript display..."
    LONG_BIN="$ROOT/.local/desktop-long-transcript"
    xcrun swiftc -parse-as-library -swift-version 5 -D DESKTOP_UI_TEST \
      -target "$(uname -m)-apple-macosx14.0" \
      -module-cache-path "$ROOT/.local/swift-cache" \
      "$ROOT/desktop/MeetingNotesMarkdown.swift" "$ROOT/desktop/MeetingDesk.swift" "$ROOT/tests/desktop_long_transcript.swift" \
      -o "$LONG_BIN"
    "$LONG_BIN"
fi

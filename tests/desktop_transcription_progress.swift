// Compile with -D DESKTOP_UI_TEST alongside MeetingDesk.swift.
// Checks transcription progress rules without launching the UI.
import Foundation

@main
struct TranscriptionProgressCheck {
    static func main() {
        var failed = 0
        func expect(_ name: String, _ condition: Bool, _ detail: String = "") {
            if condition {
                print("OK \(name)")
            } else {
                fputs("FAIL \(name)\(detail.isEmpty ? "" : ": \(detail)")\n", stderr)
                failed += 1
            }
        }

        expect("json int from Int", deskJSONInt(42) == 42)
        expect("json int from NSNumber", deskJSONInt(NSNumber(value: 7)) == 7)
        expect("json int missing", deskJSONInt(nil) == nil)

        var state = startTranscriptionProgress(folder: "/meeting-a", generation: 3)
        expect("new run has no percent", state.percent == nil && state.waterFill == 0 && state.displayedPercent == nil)
        expect("new run caption", transcriptionGlassCaption(state) == "準備開始")

        state = applyTranscriptionProgress(
            state, generation: 3, stage: "normalize", status: "started",
            message: "", percent: nil, remainingMinutes: nil
        )
        expect("prepare stage caption", transcriptionGlassCaption(state) == "準備音訊")
        expect("prepare has empty glass", state.waterFill == 0 && state.displayedPercent == nil)

        let normalizePath = applyTranscriptionProgress(
            state, generation: 3, stage: "normalize", status: "finished",
            message: "/tmp/fixture_norm16k.wav", percent: nil, remainingMinutes: nil
        )
        expect(
            "path message uses stage label",
            transcriptionProgressMessage(message: "/tmp/fixture_norm16k.wav", stage: "normalize") == "準備音訊"
        )
        expect(
            "tilde path uses stage label",
            transcriptionProgressMessage(message: "~/MeetingRecords/fixture_norm16k.wav", stage: "normalize") == "準備音訊"
        )
        expect(
            "plain progress text stays",
            transcriptionProgressMessage(message: "Whisper 正在轉錄", stage: "transcribe") == "Whisper 正在轉錄"
        )
        expect("normalize finish hides path", transcriptionGlassCaption(normalizePath) == "準備音訊")
        expect("normalize finish voiceover hides path", transcriptionAccessibilityValue(normalizePath) == "準備音訊")

        state = applyTranscriptionProgress(
            state, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 0%", percent: 0, remainingMinutes: nil
        )
        expect("zero percent is kept", state.percent == 0 && state.displayedPercent == 0 && state.waterFill == 0)

        state = applyTranscriptionProgress(
            state, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 42%，估計還要約 6 分鐘", percent: 42, remainingMinutes: 6
        )
        expect("percent and remaining", state.percent == 42 && state.remainingMinutes == 6)
        expect("half height fill", abs(state.waterFill - 0.42) < 0.0001)
        expect("remaining caption", transcriptionGlassCaption(state) == "估計還要約 6 分鐘")
        expect("voiceover value", transcriptionAccessibilityValue(state) == "42%，估計還要約 6 分鐘")
        expect("meter fill", transcriptionMeterSecondFill(state, meetingId: "/meeting-a") == 0.42)
        expect("other meeting has no meter fill", transcriptionMeterSecondFill(state, meetingId: "/meeting-b") == nil)
        expect("glass only on active meeting", transcriptionGlassVisible(state, meetingId: "/meeting-a"))
        expect("glass hidden on other meeting", !transcriptionGlassVisible(state, meetingId: "/meeting-b"))

        let stale = applyTranscriptionProgress(
            state, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 18%", percent: 18, remainingMinutes: 9
        )
        expect("percent never goes backward", stale.percent == 42 && stale.remainingMinutes == 6)

        let noEstimate = applyTranscriptionProgress(
            state, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 55%", percent: 55, remainingMinutes: nil
        )
        expect("missing remaining uses backend text", transcriptionGlassCaption(noEstimate) == "轉錄中 55%")
        expect("missing remaining clears old estimate", noEstimate.remainingMinutes == nil)

        let lateGeneration = applyTranscriptionProgress(
            state, generation: 2, stage: "transcribe", status: "progress",
            message: "轉錄中 90%", percent: 90, remainingMinutes: 1
        )
        expect("late generation ignored", lateGeneration.percent == 42)

        var stopped = state
        stopped.stopping = true
        let afterCancel = applyTranscriptionProgress(
            stopped, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 80%", percent: 80, remainingMinutes: 2
        )
        expect("late event after cancel ignored", afterCancel.percent == 42 && afterCancel.stopping)
        expect("cancel hides glass", !transcriptionGlassVisible(afterCancel, meetingId: "/meeting-a"))
        expect("stop keeps meter on same meeting", transcriptionMeterVisible(afterCancel, meetingId: "/meeting-a"))
        expect("stop meter hidden on other meeting", !transcriptionMeterVisible(afterCancel, meetingId: "/meeting-b"))
        expect(
            "stop ignores cancelled english progress",
            transcriptionVisibleProgress(incoming: "Operation cancelled", stopping: true) == "正在停止並保留音檔"
        )
        expect(
            "running progress stays incoming",
            transcriptionVisibleProgress(incoming: "準備音訊", stopping: false) == "準備音訊"
        )
        expect(
            "completion resets preview only on transcribed meeting",
            transcriptionCompletionResetsPreview(selected: "/meeting-a", transcribedFolder: "/meeting-a")
        )
        expect(
            "completion keeps other meeting preview tab",
            !transcriptionCompletionResetsPreview(selected: "/meeting-b", transcribedFolder: "/meeting-a")
        )

        let failedState = applyTranscriptionProgress(
            state, generation: 3, stage: "transcribe", status: "failed",
            message: "失敗", percent: nil, remainingMinutes: nil
        )
        expect("failed status stops glass", failedState.stopping && !failedState.showsGlass)

        let organizing = applyTranscriptionProgress(
            state, generation: 3, stage: "preclean", status: "started",
            message: "", percent: nil, remainingMinutes: nil
        )
        expect("organizing is full glass", organizing.displayedPercent == 100 && organizing.waterFill == 1)
        expect("organizing caption", transcriptionGlassCaption(organizing) == "整理逐字稿段落")
        expect("organizing voiceover", transcriptionAccessibilityValue(organizing) == "100%，整理逐字稿段落")

        let restarted = startTranscriptionProgress(folder: "/meeting-a", generation: 4)
        expect("restart drops old percent", restarted.percent == nil && restarted.remainingMinutes == nil)
        let polluted = applyTranscriptionProgress(
            restarted, generation: 3, stage: "transcribe", status: "progress",
            message: "轉錄中 42%", percent: 42, remainingMinutes: 6
        )
        expect("previous run cannot pollute next run", polluted.percent == nil)

        let pending = Meeting([
            "id": "/meeting-a", "title": "範例會議", "date": "2030-01-01 10:00",
            "status": "待轉錄", "needs_organization": false, "organization_message": "",
            "raw_candidates": [], "error": "", "next_step": "", "profile": "",
            "notes_format": "auto", "notes_profile": "",
            "raw": false, "prepared": false, "corrected": false, "cleaned": false,
            "notes": false, "clean_handoff": false, "reviewed": false,
        ])
        expect("pending hides preview chrome", hidesPreviewChrome(meeting: pending, transcription: .idle))

        let prepared = Meeting([
            "id": "/meeting-a", "title": "範例會議", "date": "2030-01-01 10:00",
            "status": "待清洗", "needs_organization": false, "organization_message": "",
            "raw_candidates": [], "error": "", "next_step": "", "profile": "",
            "notes_format": "auto", "notes_profile": "",
            "raw": true, "prepared": true, "corrected": false, "cleaned": false,
            "notes": false, "clean_handoff": false, "reviewed": false,
        ])
        expect("prepared shows preview chrome", !hidesPreviewChrome(meeting: prepared, transcription: .idle))
        expect("retranscribe hides preview chrome", hidesPreviewChrome(meeting: prepared, transcription: state))

        let held = holdTranscriptionProgress(state)
        expect("success hold stays full glass", held.holding && held.displayedPercent == 100 && held.waterFill == 1)
        expect("success hold caption", transcriptionGlassCaption(held) == "整理逐字稿段落")
        expect("success hold keeps action bar", transcriptionHoldKeepsActionBar(held, meetingId: "/meeting-a"))
        expect(
            "hold waits for preview",
            !transcriptionHoldShouldClear(state: held, selected: "/meeting-a", meetingPresent: true, previewReady: false, failed: false)
        )
        expect(
            "hold clears after preview",
            transcriptionHoldShouldClear(state: held, selected: "/meeting-a", meetingPresent: true, previewReady: true, failed: false)
        )
        expect(
            "hold clears when switching away",
            transcriptionHoldShouldClear(state: held, selected: "/meeting-b", meetingPresent: true, previewReady: false, failed: false)
        )
        expect(
            "hold clears on home",
            transcriptionHoldShouldClear(state: held, selected: nil, meetingPresent: true, previewReady: false, failed: false)
        )
        expect(
            "hold clears when meeting removed",
            transcriptionHoldShouldClear(state: held, selected: "/meeting-a", meetingPresent: false, previewReady: false, failed: false)
        )
        expect(
            "hold clears on read failure",
            transcriptionHoldShouldClear(state: held, selected: "/meeting-a", meetingPresent: true, previewReady: false, failed: true)
        )
        expect(
            "cancel does not hold",
            !transcriptionHoldShouldClear(state: afterCancel, selected: "/meeting-a", meetingPresent: true, previewReady: false, failed: false)
        )
        expect("other meeting preview stays", !transcriptionCompletionResetsPreview(selected: "/meeting-b", transcribedFolder: "/meeting-a"))

        if failed > 0 { exit(1) }
    }
}

// Compile with -D DESKTOP_UI_TEST alongside MeetingDesk.swift.
// Checks meeting-detail stage mapping from structured flags, not status text.
import Foundation

func meetingFixture(
    needsOrganization: Bool = false,
    raw: Bool = false,
    prepared: Bool = false,
    cleaned: Bool = false,
    reviewed: Bool = false,
    notes: Bool = false,
    cleanHandoff: Bool = false,
    status: String = "ignored"
) -> Meeting {
    Meeting([
        "id": "/fixture",
        "title": "社區讀書會籌備",
        "date": "2026-12-04 19:14",
        "status": status,
        "needs_organization": needsOrganization,
        "organization_message": "",
        "raw_candidates": [],
        "error": "",
        "next_step": "",
        "profile": "",
        "notes_format": "auto",
        "notes_profile": "",
        "raw": raw,
        "prepared": prepared,
        "corrected": false,
        "cleaned": cleaned,
        "notes": notes,
        "clean_handoff": cleanHandoff,
        "reviewed": reviewed,
    ])
}

@main
struct StageActionCheck {
    static func main() {
        let cases: [(String, Meeting, MeetingActionStage)] = [
            ("organize ignores later flags", meetingFixture(needsOrganization: true, prepared: true, cleaned: true, reviewed: true, notes: true), .organize),
            ("pending transcription", meetingFixture(status: "處理失敗 · 可重試"), .pendingTranscription),
            ("pending prepare", meetingFixture(raw: true, status: "已取消 · 可繼續"), .pendingPrepare),
            ("pending clean", meetingFixture(raw: true, prepared: true), .pendingClean),
            ("waiting clean import", meetingFixture(raw: true, prepared: true, cleanHandoff: true), .waitingCleanImport),
            ("pending review even if status says changed", meetingFixture(raw: true, prepared: true, cleaned: true, status: "內容已變更 · 待重新檢查"), .pendingReview),
            ("pending notes", meetingFixture(raw: true, prepared: true, cleaned: true, reviewed: true), .pendingNotes),
            ("has notes", meetingFixture(raw: true, prepared: true, cleaned: true, reviewed: true, notes: true), .hasNotes),
        ]
        var failed = 0
        for (name, meeting, expected) in cases {
            let actual = meetingActionStage(meeting)
            if actual != expected {
                fputs("FAIL \(name): expected \(expected.rawValue), got \(actual.rawValue)\n", stderr)
                failed += 1
            } else {
                print("OK \(name)")
            }
        }
        if failed > 0 { exit(1) }
    }
}

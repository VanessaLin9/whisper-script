// Compile with -D DESKTOP_UI_TEST alongside MeetingDesk.swift.
// Checks import failure wording, meeting-switch notice clearing, and the failure sheet.
import AppKit
import Foundation
import SwiftUI

@main
struct ImportResultCheck {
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

        let userFacing: [(String, String)] = [
            ("inspect", "請等待目前操作完成，再匯入音檔。"),
            ("import", "這個錄音已經匯入過了（會議：社區讀書會籌備），不會覆蓋原本的檔案。"),
            ("inspect", "請選擇 m4a、wav、mp3 或其他支援的音訊檔。"),
            ("inspect", "這個音檔是空的，請重新選擇有內容的錄音檔。"),
            ("inspect", "這個音檔無法讀取或已損壞，請重新選擇有效的音訊檔。"),
            ("import", "會議資料夾空間不足，請清出空間後重試。"),
            ("import_job", "尚未在 outbox 找到這個工作的結果。"),
            ("import_job", "逐字稿或時間軸已變更，請重新建立清洗工作。"),
            ("import_cleaned", "清洗稿縮短 35.0%，超過 20%。請確認是否誤做摘要或遺漏；原檔仍保留在選取的位置。"),
            ("import_cleaned", "清洗稿不可空白。"),
            ("import_cleaned", "清洗稿必須是 UTF-8 文字檔。"),
            ("import_notes", "AI 助理尚未產出這個會議記錄工作的結果。請查看或複製「準備會議記錄交接」中的指令，交給 AI 助理完成後再匯入。"),
            ("import_notes", "清洗稿已變更或尚未確認，請重新建立會議記錄工作。"),
            ("import_notes", "會議記錄檔已存在且內容不同，已停止匯入。"),
            ("import_notes", "會議記錄草稿已匯入。請確認內容。這次沒有寫入 Notion。"),
            ("import_job", "coverage map 不是有效的 JSON。"),
            ("import_job", "coverage map 要能回到來源，並標明放入哪個段落。"),
            ("import_job", "清洗結果必須放在這個工作約定的 outbox 檔案。"),
            ("import", "這個資料夾裡有 2 份錄音的逐字稿，Meeting Desk 一次只能處理一份。請選擇要處理哪一份，或把另一份移到新的會議資料夾。"),
            ("process", "medium 模型尚未下載。請在 Meeting Desk 完成模型下載，再重新開始轉錄。"),
            ("list_jobs", "status 含有不支援的值；可用 queued、running、done、failed、stale、imported。"),
            ("handoff", "profile 必須含有 key、path 與 sha256。"),
            ("review", "內容已確認，但自動建立會議記錄工作失敗：提示詞已變更，請重新建立會議記錄工作。"),
        ]
        for (action, message) in userFacing {
            let presented = failurePresentation(message, action: action)
            expect("keep \(message)", presented.text == message && presented.details.isEmpty,
                   "got \(presented.text) / \(presented.details)")
        }

        let technical: [(String, String, String)] = [
            ("import", "No such file or directory: '/tmp/fixture/meeting.m4a'",
             "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"),
            ("inspect", "FileNotFoundError: [Errno 2] /Users/example/fixture.wav",
             "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"),
            ("import", "No such file or directory: '/範例/meeting.m4a' ffmpeg exited with code 1",
             "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"),
            ("import", "找不到檔案：~/Fixture/meeting.m4a",
             "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"),
            ("import", "無法讀取 D:\\Fixture\\meeting.wav",
             "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"),
            ("import_cleaned", "無法讀取 /tmp/fixture/cleaned.txt",
             "清洗稿匯入失敗。請確認工作結果或選取的文字檔後重試。"),
            ("import_job", "Traceback (most recent call last): ValueError",
             "清洗稿匯入失敗。請確認工作結果或選取的文字檔後重試。"),
            ("import_notes", "Permission denied: /var/folders/xx/notes.md",
             "會議記錄匯入失敗。請確認工作結果後重試。"),
            ("process", "whisper-cli failed with exit code 1",
             "轉錄或匯入未完成。請檢查音檔、模型及可用空間。"),
            ("review", "內容已確認，但自動建立會議記錄工作失敗：PermissionError: [Errno 13] Permission denied",
             "內容已確認，但自動建立會議記錄工作失敗。"),
        ]
        for (action, message, generic) in technical {
            let presented = failurePresentation(message, action: action)
            expect("rewrite \(action) \(message)", presented.text == generic && presented.details == message,
                   "got \(presented.text) / \(presented.details)")
        }

        let desk = Desk()
        desk.selected = "/fixture-a"
        desk.notice = "清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。"
        desk.selectMeeting("/fixture-b")
        expect("user switch clears notice", desk.notice.isEmpty && desk.selected == "/fixture-b")

        desk.notice = "會議記錄草稿已匯入。請確認內容。這次沒有寫入 Notion。"
        desk.selected = "/fixture-c"
        expect("programmatic switch keeps notice",
               desk.notice == "會議記錄草稿已匯入。請確認內容。這次沒有寫入 Notion。")

        desk.notice = "清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。"
        desk.reportFailure("清洗稿不可空白。", action: "import_cleaned")
        expect("failure clears success notice",
               desk.notice.isEmpty && desk.error == "清洗稿不可空白。" && desk.errorDetails.isEmpty)

        let duplicate = "這個錄音已經匯入過了（會議：Weekly Sync With Design Team / A），不會覆蓋原本的檔案。"
        desk.reportExistingImport(duplicate)
        expect("existing import stays original", desk.error == duplicate && desk.errorDetails.isEmpty)

        desk.presentNotice("清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。")
        expect("new notice replaces failure", desk.error == nil && !desk.notice.isEmpty)

        failed += runWindowChecks()
        if failed > 0 { exit(1) }
    }

    static func pump(_ seconds: TimeInterval = 0.35) {
        RunLoop.current.run(until: Date().addingTimeInterval(seconds))
    }

    static func runWindowChecks() -> Int {
        let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            .appendingPathComponent(".local/import-ui-test", isDirectory: true)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        setenv("WHISPER_SCRIPT_CONFIG_DIR", root.appendingPathComponent("config").path, 1)
        setenv("WHISPER_SCRIPT_DATA_DIR", root.appendingPathComponent("data").path, 1)
        // 沒有 .env 時不讀 MEETING_RECORDS_DIR，要用設定檔指定，否則會讀到正式會議資料。
        try! FileManager.default.createDirectory(at: root.appendingPathComponent("config"), withIntermediateDirectories: true)
        try! JSONSerialization.data(withJSONObject: ["output_root": root.appendingPathComponent("records").path])
            .write(to: root.appendingPathComponent("config/desktop_settings.json"))

        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let desk = Desk()
        let window = NSWindow(
            contentRect: NSRect(x: 80, y: 80, width: 1000, height: 680),
            styleMask: [.titled, .closable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "import-ui-test"
        window.contentView = NSHostingView(rootView: ContentView(desk: desk))
        window.makeKeyAndOrderFront(nil)
        pump(0.6)
        if window.contentView == nil || !window.isVisible {
            print("SKIP window checks: sandbox could not show a test window")
            window.close()
            return 0
        }

        var failed = 0
        func expect(_ name: String, _ condition: Bool) {
            if condition { print("OK \(name)") }
            else {
                fputs("FAIL \(name)\n", stderr)
                failed += 1
            }
        }

        desk.dismissFailure()
        desk.notice = ""
        pump(0.2)
        desk.error = "清洗稿不可空白。"
        pump(0.6)
        guard let errorSheet = window.attachedSheet else {
            expect("error sheet appears", false)
            window.close()
            return failed
        }
        expect("error sheet height stays compact", errorSheet.frame.height < 260)
        expect("error sheet width near 360", abs(errorSheet.frame.width - 360) < 40)

        let returnEvent = NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
            windowNumber: errorSheet.windowNumber, context: nil,
            characters: "\r", charactersIgnoringModifiers: "\r", isARepeat: false, keyCode: 36
        )!
        expect("return closes error sheet", errorSheet.performKeyEquivalent(with: returnEvent))
        pump(0.4)
        expect("return clears error", desk.error == nil && window.attachedSheet == nil)

        desk.error = "清洗稿不可空白。"
        pump(0.5)
        if let sheet = window.attachedSheet {
            let escapeEvent = NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
                windowNumber: sheet.windowNumber, context: nil,
                characters: "\u{1b}", charactersIgnoringModifiers: "\u{1b}", isARepeat: false, keyCode: 53
            )!
            expect("escape closes error sheet", sheet.performKeyEquivalent(with: escapeEvent))
            pump(0.4)
            expect("escape clears error", desk.error == nil)
        } else {
            expect("escape sheet appears", false)
        }

        desk.showSettings = true
        pump(0.6)
        let settingsSheet = window.attachedSheet
        expect("settings sheet opens", settingsSheet != nil)
        desk.errorDetails = "Permission denied: /tmp/fixture/notes.md"
        desk.error = "會議記錄匯入失敗。請確認工作結果後重試。"
        pump(0.6)
        expect("error attaches on settings sheet", settingsSheet?.attachedSheet != nil)
        expect("settings sheet stays open", window.attachedSheet === settingsSheet)
        desk.showErrorDetails = true
        pump(0.5)
        if let details = settingsSheet?.attachedSheet?.attachedSheet ?? settingsSheet?.attachedSheet {
            let detailsReturn = NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
                windowNumber: details.windowNumber, context: nil,
                characters: "\r", charactersIgnoringModifiers: "\r", isARepeat: false, keyCode: 36
            )!
            expect("return closes details", details.performKeyEquivalent(with: detailsReturn))
            pump(0.4)
            expect("details close returns to error", desk.showErrorDetails == false && desk.error != nil)
        } else {
            expect("details sheet appears", false)
        }

        desk.dismissFailure()
        desk.showSettings = false
        pump(0.5)

        for round in 1...3 {
            desk.reportFailure("No such file or directory: '/a'", action: "import")
            pump(0.5)
            desk.showErrorDetails = true
            pump(0.5)
            let details = window.attachedSheet
            expect("round \(round) details parent is main", details?.sheetParent === window)
            desk.showErrorDetails = false
            pump(0.5)
            expect("round \(round) back to error on main", window.attachedSheet?.sheetParent === window)
            desk.dismissFailure()
            pump(2.0)
            expect("round \(round) main unlocked", window.attachedSheet == nil)
        }

        desk.reportFailure("No such file or directory: '/a'", action: "import")
        pump(0.5)
        desk.dismissFailure()
        desk.reportFailure("清洗稿不可空白。", action: "import_cleaned")
        pump(0.6)
        expect("rapid replace shows new error", desk.error == "清洗稿不可空白。" && window.attachedSheet != nil)
        desk.dismissFailure()
        pump(2.0)
        expect("rapid replace unlocks main", window.attachedSheet == nil)

        desk.showSettings = true
        pump(0.6)
        let settingsAgain = window.attachedSheet
        expect("settings reopen", settingsAgain != nil)
        desk.reportFailure("No such file or directory: '/a'", action: "import")
        pump(0.5)
        desk.showErrorDetails = true
        pump(0.5)
        expect("settings details stay on settings sheet", settingsAgain?.attachedSheet?.sheetParent === settingsAgain)
        desk.showErrorDetails = false
        pump(0.5)
        desk.dismissFailure()
        pump(2.0)
        expect("settings sheet remains", window.attachedSheet === settingsAgain)
        expect("settings sheet has no child sheet", settingsAgain?.attachedSheet == nil)
        desk.showSettings = false
        pump(0.4)
        window.close()
        return failed
    }
}

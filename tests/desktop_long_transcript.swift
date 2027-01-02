// Compile with -D DESKTOP_UI_TEST alongside MeetingDesk.swift.
// Checks that long transcripts open quickly and stay selectable as one document.
import AppKit
import SwiftUI

@main
struct LongTranscriptCheck {
    static func main() {
        var failed = 0
        func expect(_ name: String, _ condition: Bool, _ detail: String = "") {
            if condition { print("OK \(name)") }
            else {
                fputs("FAIL \(name)\(detail.isEmpty ? "" : ": \(detail)")\n", stderr)
                failed += 1
            }
        }
        func find(_ view: NSView?) -> TranscriptTextView? {
            guard let view else { return nil }
            if let match = view as? TranscriptTextView { return match }
            for child in view.subviews { if let match = find(child) { return match } }
            return nil
        }

        NSApplication.shared.setActivationPolicy(.accessory)
        let text = (1...1000).map { "第 \($0) 段，我們先確認這週的時程，再把範圍縮小，看效果如何。" }.joined(separator: "\n")
        let host = NSHostingView(rootView: ScrollView { TranscriptText(text: text, label: "原始稿").frame(maxWidth: 640) })
        let window = NSWindow(contentRect: NSRect(x: 80, y: 80, width: 700, height: 500),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        // 改用單一 SwiftUI Text 時，這一步要二十多秒；上限放寬，避免忙碌的電腦誤判。
        let started = Date()
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        host.displayIfNeeded()
        let elapsed = Date().timeIntervalSince(started)
        expect("1000 lines open without a long stall", elapsed < 3, "\(elapsed)s")

        guard let view = find(host) else {
            expect("transcript view exists", false)
            exit(1)
        }
        expect("whole transcript is present", view.string == text)
        expect("height covers every line", view.frame.height > 1000 * 17, "\(view.frame.height)")
        expect("read only but selectable", !view.isEditable && view.isSelectable)
        expect("label is readable", view.accessibilityLabel() == "原始稿")
        expect("audio drops reach the window", view.registeredDraggedTypes.isEmpty)

        view.selectAll(nil)
        expect("select all spans lines", view.selectedRange().length == (text as NSString).length)
        let board = NSPasteboard(name: NSPasteboard.Name("meeting-desk-long-transcript-test"))
        defer { board.releaseGlobally() }
        expect("copy gives plain text", view.writeSelection(to: board, types: view.writablePasteboardTypes) && board.string(forType: .string) == text)
        view.show(text)
        expect("same text keeps the selection", view.selectedRange().length == (text as NSString).length)
        view.show("新的內容")
        expect("new text clears the selection", view.string == "新的內容" && view.selectedRange().length == 0)
        expect("height follows new text", view.height(forWidth: 640) < 60)
        expect("narrow width wraps", view.height(forWidth: 30) > view.height(forWidth: 640))
        view.show("")
        expect("empty text is safe", view.height(forWidth: 640) >= 0)

        window.close()
        if failed > 0 { exit(1) }
    }
}

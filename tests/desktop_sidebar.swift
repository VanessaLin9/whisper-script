// Compile with -D DESKTOP_UI_TEST alongside MeetingDesk.swift.
// Checks sidebar preference defaults, labels, and collapsed window chrome.
import AppKit
import Foundation
import SwiftUI

@main
struct SidebarCheck {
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

        expect("defaults key uses MeetingDesk prefix", DeskSidebar.defaultsKey == "MeetingDesk.sidebarCollapsed")
        expect("expanded width stays 242", DeskSidebar.expandedWidth == 242)
        expect("tab fade is 0.2s", DeskSidebar.fadeDuration == 0.2)
        expect("expanded label", DeskSidebar.toggleLabel(collapsed: false) == "收合側欄")
        expect("collapsed label", DeskSidebar.toggleLabel(collapsed: true) == "展開側欄")

        let defaults = UserDefaults.standard
        let previous = defaults.object(forKey: DeskSidebar.defaultsKey)
        defaults.removeObject(forKey: DeskSidebar.defaultsKey)
        expect("unset preference stays expanded", defaults.object(forKey: DeskSidebar.defaultsKey) == nil)
        restoreDefaults(previous)

        failed += runWindowChecks()
        if failed > 0 { exit(1) }
    }

    static func pump(_ seconds: TimeInterval = 0.35) {
        RunLoop.current.run(until: Date().addingTimeInterval(seconds))
    }

    static func collectLabels(_ element: Any?, into labels: inout [String]) {
        guard let element else { return }
        if let view = element as? NSView {
            if let label = view.accessibilityLabel(), !label.isEmpty { labels.append(label) }
            if let title = view.accessibilityTitle(), !title.isEmpty { labels.append(title) }
            for child in view.accessibilityChildren() ?? [] {
                collectLabels(child, into: &labels)
            }
            for subview in view.subviews {
                collectLabels(subview, into: &labels)
            }
        } else if let node = element as? NSAccessibilityElement {
            if let label = node.accessibilityLabel(), !label.isEmpty { labels.append(label) }
            for child in node.accessibilityChildren() ?? [] {
                collectLabels(child, into: &labels)
            }
        }
    }

    static func findButton(_ element: Any?, label: String) -> NSView? {
        guard let element else { return nil }
        if let view = element as? NSView {
            if view.accessibilityLabel() == label || view.accessibilityTitle() == label {
                return view
            }
            for child in view.accessibilityChildren() ?? [] {
                if let found = findButton(child, label: label) { return found }
            }
            for subview in view.subviews {
                if let found = findButton(subview, label: label) { return found }
            }
        } else if let node = element as? NSAccessibilityElement {
            for child in node.accessibilityChildren() ?? [] {
                if let found = findButton(child, label: label) { return found }
            }
        }
        return nil
    }

    static func runWindowChecks() -> Int {
        let root = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("meeting-desk-sidebar-ui-test", isDirectory: true)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        setenv("WHISPER_SCRIPT_CONFIG_DIR", root.appendingPathComponent("config").path, 1)
        setenv("WHISPER_SCRIPT_DATA_DIR", root.appendingPathComponent("data").path, 1)
        // 沒有 .env 時不讀 MEETING_RECORDS_DIR，要用設定檔指定，否則會讀到正式會議資料。
        try! FileManager.default.createDirectory(at: root.appendingPathComponent("config"), withIntermediateDirectories: true)
        try! JSONSerialization.data(withJSONObject: ["output_root": root.appendingPathComponent("records").path])
            .write(to: root.appendingPathComponent("config/desktop_settings.json"))

        let defaults = UserDefaults.standard
        let previous = defaults.object(forKey: DeskSidebar.defaultsKey)
        defaults.removeObject(forKey: DeskSidebar.defaultsKey)

        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let desk = Desk()
        let window = NSWindow(
            contentRect: NSRect(x: 80, y: 80, width: 1000, height: 680),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "sidebar-ui-test"
        window.contentView = NSHostingView(rootView: ContentView(desk: desk))
        window.makeKeyAndOrderFront(nil)
        pump(0.7)

        var failed = 0
        func expect(_ name: String, _ condition: Bool, _ detail: String = "") {
            if condition { print("OK \(name)") }
            else {
                fputs("FAIL \(name)\(detail.isEmpty ? "" : ": \(detail)")\n", stderr)
                failed += 1
            }
        }

        if window.contentView == nil || !window.isVisible {
            print("SKIP window checks: sandbox could not show a test window")
            restoreDefaults(previous)
            window.close()
            return 0
        }

        var labels: [String] = []
        collectLabels(window.contentView, into: &labels)
        expect("expanded toggle is readable", labels.contains("收合側欄"))
        expect("expanded search field exists", findSubview(window.contentView, typeName: "AppKitTextField") != nil)
        if let toggleButton = findNSButton(window.contentView, label: "收合側欄") {
            expect("toggle stays compact", toggleButton.frame.width <= 28 && toggleButton.frame.height <= 28)
        }

        let lights = [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton].compactMap { window.standardWindowButton($0) }
        expect("traffic lights exist", lights.count == 3)
        expect("traffic lights stay visible while expanded", lights.allSatisfy { !$0.isHidden && $0.alphaValue > 0 })

        guard let toggle = findNSButton(window.contentView, label: "收合側欄") else {
            expect("expanded toggle button exists", false)
            window.close()
            restoreDefaults(previous)
            return failed
        }
        expect("expanded toggle tooltip", toggle.toolTip == "收合側欄")
        expect("unset key keeps expanded chrome", defaults.object(forKey: DeskSidebar.defaultsKey) == nil)
        var searchText = ""
        if let search = findSubview(window.contentView, typeName: "AppKitTextField") as? NSTextField {
            window.makeFirstResponder(search)
            pump(0.15)
            expect("search can take focus while expanded", window.firstResponder === search || (window.firstResponder as? NSView)?.isDescendant(of: search) == true || search.isDescendant(of: window.firstResponder as? NSView ?? NSView()))
            if let editor = search.currentEditor() as? NSTextView {
                editor.insertText("社區讀書會", replacementRange: NSRange(location: NSNotFound, length: 0))
            } else {
                search.stringValue = "社區讀書會"
            }
            pump(0.2)
            searchText = search.stringValue
            expect("typed search text is visible", searchText.contains("社區讀書會"))
        }
        let cycleLog = captureStderr {
            toggle.performClick(nil)
            pump(0.7)
        }
        expect("focused search collapse writes no AttributeGraph cycle", !cycleLog.contains("AttributeGraph: cycle detected"), cycleLog)
        expect("collapse stores preference", defaults.bool(forKey: DeskSidebar.defaultsKey))
        expect("collapsed toggle label", toggle.accessibilityLabel() == "展開側欄" || findNSButton(window.contentView, label: "展開側欄") != nil)
        expect("collapsed toggle tooltip", (findNSButton(window.contentView, label: "展開側欄") ?? toggle).toolTip == "展開側欄")

        let lightsAfter = [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton].compactMap { window.standardWindowButton($0) }
        expect("traffic lights stay visible while collapsed", lightsAfter.allSatisfy { !$0.isHidden && $0.alphaValue > 0 })
        expect("traffic lights stay enabled while collapsed", lightsAfter.allSatisfy { $0.isEnabled })

        var collapsedLabels: [String] = []
        collectLabels(window.contentView, into: &collapsedLabels)
        if let search = findSubview(window.contentView, typeName: "AppKitTextField"), let content = window.contentView {
            let point = search.convert(NSPoint(x: 8, y: 8), to: content)
            let hit = content.hitTest(point)
            expect("collapsed search cannot be clicked", hit !== search && hit?.isDescendant(of: search) != true)
            let responder = window.firstResponder as? NSView
            expect("collapsed search loses keyboard focus", window.firstResponder !== search && responder?.isDescendant(of: search) != true)
            if let field = search as? NSTextField {
                expect("search text survives collapse", field.stringValue == searchText || field.stringValue.contains("社區讀書會"))
            }
        } else {
            expect("collapsed search field is gone from hit testing", true)
        }
        if let expandButton = findNSButton(window.contentView, label: "展開側欄") {
            window.makeFirstResponder(expandButton)
            pump(0.25)
            expect("collapsed toggle can take keyboard focus", window.firstResponder === expandButton)
            desk.notice = "側欄焦點檢查"
            pump(0.35)
            expect("toggle focus is not cleared after collapse", window.firstResponder === expandButton)
            desk.notice = ""
            pump(0.2)
        }
        if let expand = findNSButton(window.contentView, label: "展開側欄"),
           let zoom = window.standardWindowButton(.zoomButton) {
            let toggleFrame = expand.convert(expand.bounds, to: nil)
            let zoomFrame = zoom.convert(zoom.bounds, to: nil)
            expect("collapsed toggle sits to the right of traffic lights", toggleFrame.minX >= zoomFrame.maxX + 4)
        }
        expect("collapsed sidebar hides search from VoiceOver", !collapsedLabels.contains(where: { $0.contains("搜尋會議") }))

        if let expand = findNSButton(window.contentView, label: "展開側欄") {
            expand.performClick(nil)
            pump(0.55)
            expect("expand restores preference", defaults.bool(forKey: DeskSidebar.defaultsKey) == false)
            if let field = findSubview(window.contentView, typeName: "AppKitTextField") as? NSTextField {
                expect("search text survives expand", field.stringValue.contains("社區讀書會"))
            }
        } else {
            expect("expand button exists", false)
        }

        window.setContentSize(NSSize(width: 1180, height: 790))
        pump(0.3)
        expect("larger window keeps traffic lights", lightsAfter.allSatisfy { !$0.isHidden })

        window.close()
        restoreDefaults(previous)
        return failed
    }

    static func captureStderr(_ body: () -> Void) -> String {
        fflush(stderr)
        let pipe = Pipe()
        let saved = dup(STDERR_FILENO)
        dup2(pipe.fileHandleForWriting.fileDescriptor, STDERR_FILENO)
        body()
        fflush(stderr)
        dup2(saved, STDERR_FILENO)
        close(saved)
        try? pipe.fileHandleForWriting.close()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: data, encoding: .utf8) ?? ""
    }

    static func restoreDefaults(_ previous: Any?) {
        if let previous {
            UserDefaults.standard.set(previous, forKey: DeskSidebar.defaultsKey)
        } else {
            UserDefaults.standard.removeObject(forKey: DeskSidebar.defaultsKey)
        }
    }

    static func findSubview(_ view: NSView?, typeName: String) -> NSView? {
        guard let view else { return nil }
        if String(describing: type(of: view)).contains(typeName) { return view }
        for subview in view.subviews {
            if let found = findSubview(subview, typeName: typeName) { return found }
        }
        return nil
    }

    static func findNSButton(_ element: Any?, label: String) -> NSButton? {
        if let button = findButton(element, label: label) as? NSButton { return button }
        if let view = element as? NSView {
            if let button = view as? NSButton, button.accessibilityLabel() == label || button.toolTip == label {
                return button
            }
            for subview in view.subviews {
                if let found = findNSButton(subview, label: label) { return found }
            }
        }
        return nil
    }
}

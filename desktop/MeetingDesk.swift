import SwiftUI
import AppKit
import Accessibility
import Darwin
import UniformTypeIdentifiers

func transcriptionLanguageLabel(_ settings: [String: Any]) -> String {
    switch settings["language"] as? String ?? "auto" {
    case "zh": return "中文"
    case "en": return "英文"
    case "ja": return "日文"
    case "ko": return "韓文"
    default: return "自動偵測"
    }
}

func readableLocalTime(_ value: String) -> String {
    let iso = ISO8601DateFormatter()
    iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    var date = iso.date(from: value)
    if date == nil {
        iso.formatOptions = [.withInternetDateTime]
        date = iso.date(from: value)
    }
    if date == nil {
        let fallback = DateFormatter()
        fallback.locale = Locale(identifier: "en_US_POSIX")
        fallback.timeZone = TimeZone(secondsFromGMT: 0)
        fallback.dateFormat = "yyyy-MM-dd'T'HH:mm:ssXXXXX"
        date = fallback.date(from: value)
    }
    guard let date else { return value }
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone.current
    formatter.dateFormat = "yyyy/MM/dd HH:mm:ss"
    return formatter.string(from: date) + "（" + TimeZone.current.identifier + "）"
}

final class MeetingListWatch {
    private let source: DispatchSourceFileSystemObject
    init?(root: String, onChange: @escaping () -> Void) {
        let fd = Darwin.open(root, Darwin.O_EVTONLY)
        guard fd >= 0 else { return nil }
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: fd, eventMask: [.write, .rename, .delete], queue: .main)
        source.setEventHandler(handler: onChange)
        source.setCancelHandler { Darwin.close(fd) }
        source.resume()
        self.source = source
    }
    func cancel() { source.cancel() }
    deinit { source.cancel() }
}

struct Meeting: Identifiable {
    let id: String
    let title: String
    let date: String
    let status: String
    let needsOrganization: Bool
    let organizationMessage: String
    let rawCandidates: [String]
    let error: String
    let nextStep: String
    let profile: String
    let notesFormat: String
    let notesProfile: String
    let raw: Bool
    let prepared: Bool
    let corrected: Bool
    let cleaned: Bool
    let notes: Bool
    let cleanHandoff: Bool
    let reviewed: Bool
    var preferredPreviewKind: String? {
        if notes { return "notes" }
        if corrected { return "corrected" }
        if prepared { return "prepared" }
        if raw { return "raw" }
        return nil
    }
    init(_ value: [String: Any]) {
        id = value["id"] as? String ?? ""
        title = value["title"] as? String ?? ""
        date = value["date"] as? String ?? ""
        status = value["status"] as? String ?? ""
        needsOrganization = value["needs_organization"] as? Bool ?? false
        organizationMessage = value["organization_message"] as? String ?? ""
        rawCandidates = value["raw_candidates"] as? [String] ?? []
        error = value["error"] as? String ?? ""
        nextStep = value["next_step"] as? String ?? ""
        profile = value["profile"] as? String ?? ""
        notesFormat = value["notes_format"] as? String ?? "auto"
        notesProfile = value["notes_profile"] as? String ?? ""
        raw = value["raw"] as? Bool ?? false
        prepared = value["prepared"] as? Bool ?? false
        corrected = value["corrected"] as? Bool ?? false
        cleaned = value["cleaned"] as? Bool ?? false
        notes = value["notes"] as? Bool ?? false
        cleanHandoff = value["clean_handoff"] as? Bool ?? false
        reviewed = value["reviewed"] as? Bool ?? false
    }
}

enum MeetingActionStage: String {
    case organize
    case pendingTranscription
    case pendingPrepare
    case pendingClean
    case waitingCleanImport
    case pendingReview
    case pendingNotes
    case hasNotes
}

/// 階段只看結構化旗標，不解析 status；失敗、取消或處理中會覆寫 status 文字（PR #59）。
/// needsOrganization 優先於後續旗標，只顯示整理畫面。
func meetingActionStage(_ meeting: Meeting) -> MeetingActionStage {
    if meeting.needsOrganization { return .organize }
    if !meeting.prepared { return meeting.raw ? .pendingPrepare : .pendingTranscription }
    if !meeting.cleaned { return meeting.cleanHandoff ? .waitingCleanImport : .pendingClean }
    if !meeting.reviewed { return .pendingReview }
    if !meeting.notes { return .pendingNotes }
    return .hasNotes
}

func deskHexColor(_ hex: UInt32, alpha: CGFloat = 1) -> NSColor {
    NSColor(
        red: CGFloat((hex >> 16) & 0xFF) / 255,
        green: CGFloat((hex >> 8) & 0xFF) / 255,
        blue: CGFloat(hex & 0xFF) / 255,
        alpha: alpha
    )
}

func deskAdaptiveColor(light: UInt32, dark: UInt32, lightAlpha: CGFloat = 1, darkAlpha: CGFloat = 1) -> Color {
    Color(nsColor: NSColor(name: nil) { appearance in
        if appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua {
            return deskHexColor(dark, alpha: darkAlpha)
        }
        return deskHexColor(light, alpha: lightAlpha)
    })
}

/// 灰藍配色集中在這裡，淺色與深色成對定義，後續批次直接取用（PR #60）。
enum DeskTheme {
    static let card = deskAdaptiveColor(light: 0xFDFEFE, dark: 0x1C2029)
    static let sidebarTop = deskAdaptiveColor(light: 0xEAEFF4, dark: 0x202530)
    static let sidebarBottom = deskAdaptiveColor(light: 0xD4DFE9, dark: 0x2B333F)
    static let actionBar = deskAdaptiveColor(light: 0xF7FAFB, dark: 0x2C3341)
    static let primaryFill = deskAdaptiveColor(light: 0x505E7D, dark: 0xB2C5D5)
    static let primaryText = deskAdaptiveColor(light: 0xFFFFFF, dark: 0x1C2029)
    static let secondaryFill = deskAdaptiveColor(light: 0xE0E8EE, dark: 0x414B59)
    static let selectedTab = deskAdaptiveColor(light: 0xDEE7ED, dark: 0x373D47)
    static let selectedMeeting = deskAdaptiveColor(light: 0xF9FAFC, dark: 0x3D4551)
    static let progressDone = deskAdaptiveColor(light: 0x5E7197, dark: 0xB2C5D5)
    static let progressTodo = deskAdaptiveColor(light: 0xE4E7E9, dark: 0x3E4451)
    static let connectedDot = deskAdaptiveColor(light: 0x3F8468, dark: 0x8FCBB0)
    static let text = deskAdaptiveColor(light: 0x2C3544, dark: 0xE8EEF3)
    static let secondaryText = deskAdaptiveColor(light: 0x6B7787, dark: 0xA7B3C0)
    static let hairline = deskAdaptiveColor(light: 0xD5DEE6, dark: 0x3A4350)
    static let danger = deskAdaptiveColor(light: 0xC2413B, dark: 0xF0A8A3)
    static let toast = deskAdaptiveColor(light: 0xF4F7F9, dark: 0x2A313C)
    static let dropFill = deskAdaptiveColor(light: 0xFDFEFE, dark: 0x1C2029, lightAlpha: 0.92, darkAlpha: 0.92)
    static let dropBorder = deskAdaptiveColor(light: 0x5E7197, dark: 0xB2C5D5)
    static let searchFill = deskAdaptiveColor(light: 0xF7FAFB, dark: 0x2C3341)
    static let confirmed = deskAdaptiveColor(light: 0x3F8468, dark: 0x8FCBB0)
    // 水杯只用少量水色，日夜都跟灰藍主題走，避免另開一套配色。
    static let glassStroke = deskAdaptiveColor(light: 0x8AA3B8, dark: 0x9BB0C2)
    static let glassWaterTop = deskAdaptiveColor(light: 0xB7D0E4, dark: 0x8AADC8)
    static let glassWaterBottom = deskAdaptiveColor(light: 0x7AA3C4, dark: 0x5A7F9C)
    static let glassWaterSurface = deskAdaptiveColor(light: 0xC5D9EA, dark: 0x9BB8D0)
    static let glassStream = deskAdaptiveColor(light: 0x7EA6C4, dark: 0x8FB4D0)
    static let glassBody = deskAdaptiveColor(light: 0xF4F8FB, dark: 0x252B36)
    static let glassHighlight = deskAdaptiveColor(light: 0xFFFFFF, dark: 0xD5E2EC, lightAlpha: 0.78, darkAlpha: 0.28)
    static let glassShadow = deskAdaptiveColor(light: 0x8AA3B8, dark: 0x000000, lightAlpha: 0.16, darkAlpha: 0.34)
    // 日間彈窗用側欄淺灰底、輸入框用白底，避免跟卡片幾乎同色（PR #61）。
    static let dialogFill = deskAdaptiveColor(light: 0xEAEFF4, dark: 0x1C2029)
    static let fieldFill = deskAdaptiveColor(light: 0xFDFEFE, dark: 0x2C3341)
    static var sidebarGradient: LinearGradient {
        LinearGradient(colors: [sidebarTop, sidebarBottom], startPoint: .top, endPoint: .bottom)
    }
}

enum DeskAppearancePreference: String, CaseIterable {
    case day
    case night
    case auto

    var title: String {
        switch self {
        case .day: return "日間"
        case .night: return "夜間"
        case .auto: return "自動"
        }
    }

    var symbol: String? {
        switch self {
        case .day: return "sun.max"
        case .night: return "moon"
        case .auto: return nil
        }
    }
}

/// 外觀偏好用 App 層級套用，讓主畫面、彈窗、系統確認視窗與選單一起切換（PR #63）。
enum DeskAppearance {
    static let defaultsKey = "MeetingDesk.appearancePreference"

    static func loadPreference() -> DeskAppearancePreference {
        // 沒設定過時預設自動，跟隨 macOS（PR #63）。
        guard let raw = UserDefaults.standard.string(forKey: defaultsKey),
              let value = DeskAppearancePreference(rawValue: raw) else {
            return .auto
        }
        return value
    }

    static func persist(_ preference: DeskAppearancePreference) {
        UserDefaults.standard.set(preference.rawValue, forKey: defaultsKey)
    }

    static func nsAppearance(for preference: DeskAppearancePreference) -> NSAppearance? {
        switch preference {
        case .day: return NSAppearance(named: .aqua)
        case .night: return NSAppearance(named: .darkAqua)
        case .auto: return nil // 交回系統外觀，切換 macOS 時不必重開（PR #63）。
        }
    }

    static func applyStoredPreference() {
        apply(loadPreference(), animated: false, originInWindow: nil)
    }

    static func apply(_ preference: DeskAppearancePreference, animated: Bool, originInWindow: NSPoint?) {
        persist(preference)
        let next = nsAppearance(for: preference)
        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        // 減少動態效果或啟動套用時直接切換，不做展開動畫（PR #63）。
        guard animated, !reduceMotion, let window = targetWindow(), let content = window.contentView else {
            setAppearance(next)
            return
        }
        reveal(on: window, content: content, appearance: next, originInWindow: originInWindow)
    }

    private static func targetWindow() -> NSWindow? {
        NSApp.keyWindow ?? NSApp.windows.first { $0.isVisible }
    }

    private static func setAppearance(_ appearance: NSAppearance?) {
        // 用 App 層級外觀，系統確認視窗、選單與檔案選擇器才會一起變（PR #63）。
        NSApp.appearance = appearance
        for window in NSApp.windows {
            window.appearance = appearance
        }
    }

    private static func reveal(on window: NSWindow, content: NSView, appearance: NSAppearance?, originInWindow: NSPoint?) {
        guard let bitmap = content.bitmapImageRepForCachingDisplay(in: content.bounds) else {
            setAppearance(appearance)
            return
        }
        content.cacheDisplay(in: content.bounds, to: bitmap)
        let snapshot = NSImage(size: content.bounds.size)
        snapshot.addRepresentation(bitmap)

        setAppearance(appearance)
        content.layoutSubtreeIfNeeded()
        window.displayIfNeeded()

        let overlay = NSImageView(frame: content.bounds)
        overlay.image = snapshot
        overlay.imageScaling = .scaleAxesIndependently
        overlay.wantsLayer = true
        overlay.autoresizingMask = [.width, .height]
        content.addSubview(overlay, positioned: .above, relativeTo: nil)

        let origin = maskOrigin(in: overlay, originInWindow: originInWindow)
        let bounds = overlay.bounds
        let maxRadius = [
            hypot(origin.x - bounds.minX, origin.y - bounds.minY),
            hypot(origin.x - bounds.maxX, origin.y - bounds.minY),
            hypot(origin.x - bounds.minX, origin.y - bounds.maxY),
            hypot(origin.x - bounds.maxX, origin.y - bounds.maxY),
        ].max() ?? max(bounds.width, bounds.height)

        let mask = CAShapeLayer()
        mask.frame = bounds
        mask.fillRule = .evenOdd
        mask.fillColor = NSColor.black.cgColor
        overlay.layer?.mask = mask

        let start = holePath(center: origin, radius: 0.5, bounds: bounds)
        let end = holePath(center: origin, radius: maxRadius + 2, bounds: bounds)
        mask.path = end

        let animation = CABasicAnimation(keyPath: "path")
        animation.fromValue = start
        animation.toValue = end
        animation.duration = 0.55
        animation.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        animation.isRemovedOnCompletion = true

        CATransaction.begin()
        CATransaction.setCompletionBlock {
            overlay.removeFromSuperview()
        }
        mask.add(animation, forKey: "deskAppearanceReveal")
        CATransaction.commit()
    }

    private static func maskOrigin(in overlay: NSView, originInWindow: NSPoint?) -> NSPoint {
        let bounds = overlay.bounds
        // 點擊座標先轉到遮罩圖層；圖層與視圖上下方向不同時再翻轉，動畫才會從按下的位置展開（PR #63）。
        let inView: NSPoint
        if let originInWindow {
            inView = overlay.convert(originInWindow, from: nil)
        } else if overlay.isFlipped {
            inView = NSPoint(x: 48, y: max(bounds.height - 36, 0))
        } else {
            inView = NSPoint(x: 48, y: 36)
        }
        let layerFlipped = overlay.layer?.isGeometryFlipped ?? overlay.isFlipped
        if overlay.isFlipped == layerFlipped {
            return inView
        }
        return NSPoint(x: inView.x, y: bounds.height - inView.y)
    }

    private static func holePath(center: NSPoint, radius: CGFloat, bounds: CGRect) -> CGPath {
        let path = CGMutablePath()
        path.addRect(bounds)
        path.addEllipse(in: CGRect(x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2))
        return path
    }
}

func sidebarDateLabel(_ value: String) -> String {
    if value.count >= 10 {
        let start = value.index(value.startIndex, offsetBy: 5)
        let end = value.index(value.startIndex, offsetBy: 10)
        let slice = String(value[start..<end])
        if slice.contains("-") { return slice }
    }
    return value
}

func cueRangeLabel(_ time: String) -> String {
    let parts = time.components(separatedBy: " --> ")
    guard parts.count == 2 else { return time }
    func short(_ value: String) -> String {
        String(value.split(separator: ",").first ?? Substring(value))
    }
    return short(parts[0]) + " – " + short(parts[1])
}

func previewKindTitle(_ kind: String) -> String {
    switch kind {
    case "raw": return "原始稿"
    case "prepared": return "預清洗稿"
    case "corrected": return "人工訂正"
    case "cleaned": return "清洗稿"
    case "notes": return "會議記錄"
    case "srt": return "時間軸"
    default: return "預覽"
    }
}

struct SubtitleCue: Identifiable {
    let id: Int
    let number: String
    let time: String
    var text: String
    init(_ value: [String: Any]) {
        id = value["id"] as? Int ?? 0
        number = value["number"] as? String ?? ""
        time = value["time"] as? String ?? ""
        text = value["text"] as? String ?? ""
    }
}

struct EditDraft: Identifiable {
    let id = UUID()
    let folder: String
    let title: String
    let kind: String
    let token: String
    let text: String
    let cues: [SubtitleCue]
}

struct RenameDraft: Identifiable {
    let id = UUID()
    let folder: String
    let title: String
}

struct NotesFormatDraft: Identifiable {
    let id = UUID()
    let mode: String
    let originalKey: String
    let name: String
    let key: String
    let description: String
}

struct HandoffNotice: Identifiable {
    let id = UUID()
    let title: String
    let instruction: String
    let path: String
}

func failureMessageContainsPath(_ message: String) -> Bool {
    if message.contains("~/") || message.contains("file://") { return true }
    if message.range(of: #"[A-Za-z]:[\\/]"#, options: .regularExpression) != nil { return true }
    // 絕對路徑前面常是引號、冒號或括號，中文檔名也要抓到。
    return message.range(of: #"(?:^|[^A-Za-z0-9._~-])/[^\s\"']+"#, options: .regularExpression) != nil
}

func failureMessageLooksTechnical(_ message: String) -> Bool {
    if failureMessageContainsPath(message) { return true }
    if message.range(of: #"Errno|Traceback|\b[A-Za-z]+Error\b|exit code|exited with"#, options: [.regularExpression, .caseInsensitive]) != nil {
        return true
    }
    let hasHan = message.range(of: #"\p{Han}"#, options: .regularExpression) != nil
    if hasHan {
        // 中文句子裡若夾了連續英文句子，仍當技術原文，避免把路徑例外秀出來。
        return message.range(of: #"(?:[A-Za-z][A-Za-z0-9_+-]*[ ,;:]+?){3}[A-Za-z][A-Za-z0-9_+-]*"#, options: .regularExpression) != nil
    }
    return message.range(of: #"[A-Za-z]{3,}"#, options: .regularExpression) != nil
}

func genericFailureMessage(for action: String) -> String {
    switch action {
    case "import", "inspect":
        return "音檔匯入失敗。請檢查音檔、會議資料夾及可用空間。"
    case "import_job", "import_cleaned":
        return "清洗稿匯入失敗。請確認工作結果或選取的文字檔後重試。"
    case "import_notes":
        return "會議記錄匯入失敗。請確認工作結果後重試。"
    case "review":
        return "內容已確認，但自動建立會議記錄工作失敗。"
    default:
        return "轉錄或匯入未完成。請檢查音檔、模型及可用空間。"
    }
}

func failurePresentation(_ message: String, action: String) -> (text: String, details: String) {
    if action == "review", message.hasPrefix("內容已確認，但自動建立會議記錄工作失敗：") {
        let reason = String(message.dropFirst("內容已確認，但自動建立會議記錄工作失敗：".count))
        if failureMessageLooksTechnical(reason) || failureMessageLooksTechnical(message) {
            return ("內容已確認，但自動建立會議記錄工作失敗。", message)
        }
        return (message, "")
    }
    if failureMessageLooksTechnical(message) {
        return (genericFailureMessage(for: action), message)
    }
    return (message, "")
}

func noticeAfterUserSelectsMeeting(currentNotice: String, previous: String?, next: String) -> String {
    previous == next ? currentNotice : ""
}

func deskJSONInt(_ value: Any?) -> Int? {
    switch value {
    case let number as Int:
        return number
    case let number as Int64:
        return Int(number)
    case let number as Double:
        guard number.isFinite else { return nil }
        return Int(number)
    case let number as NSNumber:
        return number.intValue
    default:
        return nil
    }
}

func transcriptionStageLabel(_ stage: String) -> String {
    let labels = [
        "validate_input": "檢查音訊",
        "check_outputs": "檢查輸出",
        "normalize": "準備音訊",
        "transcribe": "Whisper 正在轉錄",
        "validate_artifacts": "檢查逐字稿",
        "cleanup": "整理產物",
        "preclean": "整理逐字稿段落",
    ]
    return labels[stage] ?? stage
}

/// 同一份進度狀態給水杯、數字、剩餘時間與操作列第 2 段共用，避免各畫面各算一次。
struct TranscriptionProgressState: Equatable {
    var folder: String = ""
    var generation: Int = 0
    var running = false
    var stopping = false
    var holding = false
    var stage = ""
    var message = ""
    var percent: Int? = nil
    var remainingMinutes: Int? = nil

    static let idle = TranscriptionProgressState()

    var organizing: Bool {
        ["validate_artifacts", "cleanup", "preclean"].contains(stage)
    }

    var showsGlass: Bool { running && !stopping && !folder.isEmpty }

    var displayedPercent: Int? {
        if organizing { return 100 }
        return percent
    }

    var waterFill: Double {
        if organizing { return 1 }
        guard let percent else { return 0 }
        return Double(min(max(percent, 0), 100)) / 100
    }
}

func startTranscriptionProgress(folder: String, generation: Int) -> TranscriptionProgressState {
    TranscriptionProgressState(
        folder: folder,
        generation: generation,
        running: true,
        stopping: false,
        stage: "",
        message: "準備開始",
        percent: nil,
        remainingMinutes: nil
    )
}

func applyTranscriptionProgress(
    _ state: TranscriptionProgressState,
    generation: Int,
    stage: String,
    status: String,
    message: String,
    percent: Int?,
    remainingMinutes: Int?
) -> TranscriptionProgressState {
    // 已取消、已結束或下一次已開始時，遲到事件不可把水杯叫回來。
    guard state.running, !state.stopping, state.generation == generation else { return state }
    if status == "cancelled" || status == "failed" {
        var stopped = state
        stopped.stopping = true
        return stopped
    }
    var next = state
    if !stage.isEmpty { next.stage = stage }
    next.message = transcriptionProgressMessage(message: message, stage: next.stage, fallback: next.message)
    if next.organizing {
        next.percent = 100
        next.remainingMinutes = nil
        return next
    }
    if let percent {
        let clamped = min(max(percent, 0), 100)
        if let current = next.percent, clamped < current {
            // 同一次轉錄只往前；倒退事件連剩餘時間也不採用。
            return state
        }
        if let current = next.percent {
            if clamped > current { next.percent = clamped }
        } else {
            next.percent = clamped
        }
    }
    if let remainingMinutes, remainingMinutes >= 1, next.percent != nil {
        next.remainingMinutes = remainingMinutes
    } else if percent != nil {
        next.remainingMinutes = nil
    }
    return next
}

func transcriptionGlassCaption(_ state: TranscriptionProgressState) -> String {
    if state.organizing { return "整理逐字稿段落" }
    if state.percent != nil, let minutes = state.remainingMinutes {
        return "估計還要約 \(minutes) 分鐘"
    }
    if !state.message.isEmpty { return state.message }
    let label = transcriptionStageLabel(state.stage)
    return label.isEmpty ? "準備開始" : label
}

func transcriptionAccessibilityValue(_ state: TranscriptionProgressState) -> String {
    if let percent = state.displayedPercent {
        if state.organizing { return "\(percent)%，整理逐字稿段落" }
        if let minutes = state.remainingMinutes {
            return "\(percent)%，估計還要約 \(minutes) 分鐘"
        }
        return "\(percent)%"
    }
    return transcriptionGlassCaption(state)
}

func transcriptionGlassVisible(_ state: TranscriptionProgressState, meetingId: String) -> Bool {
    state.showsGlass && state.folder == meetingId
}

func transcriptionMeterVisible(_ state: TranscriptionProgressState, meetingId: String) -> Bool {
    // 取消後停止期間仍算同一場轉錄，進度條不可先跳回舊階段。
    state.running && !state.folder.isEmpty && state.folder == meetingId
}

func transcriptionMeterSecondFill(_ state: TranscriptionProgressState, meetingId: String) -> Double? {
    guard transcriptionGlassVisible(state, meetingId: meetingId), let percent = state.displayedPercent else { return nil }
    return Double(percent) / 100
}

let transcriptionStoppingProgress = "正在停止並保留音檔"

func transcriptionVisibleProgress(incoming: String, stopping: Bool) -> String {
    stopping ? transcriptionStoppingProgress : incoming
}

func transcriptionProgressMessage(message: String, stage: String, fallback: String = "") -> String {
    let text = message.trimmingCharacters(in: .whitespacesAndNewlines)
    let label = transcriptionStageLabel(stage)
    if text.isEmpty { return label.isEmpty ? fallback : label }
    // normalize 完成事件會把輸出路徑放進 message，畫面與 VoiceOver 都不可唸出路徑。
    if text.hasPrefix("/") || text.hasPrefix("~") {
        return label.isEmpty ? fallback : label
    }
    return text
}

func transcriptionCompletionResetsPreview(selected: String?, transcribedFolder: String) -> Bool {
    selected == transcribedFolder
}

func holdTranscriptionProgress(_ state: TranscriptionProgressState) -> TranscriptionProgressState {
    var next = state
    next.holding = true
    next.running = true
    next.stopping = false
    next.stage = "preclean"
    next.percent = 100
    next.remainingMinutes = nil
    next.message = "整理逐字稿段落"
    return next
}

func transcriptionHoldShouldClear(
    state: TranscriptionProgressState,
    selected: String?,
    meetingPresent: Bool,
    previewReady: Bool,
    failed: Bool
) -> Bool {
    guard state.holding else { return false }
    if failed { return true }
    if selected != state.folder { return true }
    if !meetingPresent { return true }
    return previewReady
}

func transcriptionHoldKeepsActionBar(_ state: TranscriptionProgressState, meetingId: String) -> Bool {
    state.holding && state.folder == meetingId
}

func hidesPreviewChrome(meeting: Meeting, transcription: TranscriptionProgressState) -> Bool {
    if transcriptionGlassVisible(transcription, meetingId: meeting.id) { return true }
    return meetingActionStage(meeting) == .pendingTranscription
}

final class Desk: ObservableObject {
    @Published var meetings: [Meeting] = []
    @Published var selected: String?
    @Published var busy = false
    @Published var processing = false
    @Published var progress = ""
    @Published var transcription = TranscriptionProgressState.idle
    private var callGeneration = 0
    @Published var notice = ""
    @Published var error: String?
    @Published var errorDetails = ""
    @Published var showErrorDetails = false
    @Published var settings: [String: Any] = [:]
    @Published var checks: [[String: Any]] = []
    @Published var profiles: [[String: Any]] = []
    @Published var profile = ""
    @Published var notesFormats: [[String: Any]] = []
    @Published var notesFormat = "auto"
    @Published var notesProfile = ""
    @Published var notesFormatDraft: NotesFormatDraft?
    @Published var preview = ""
    @Published var previewPath = ""
    @Published var previewKind = "prepared"
    @Published var previewToken = ""
    @Published var previewEditable = false
    @Published var previewEditError = ""
    @Published var previewCues: [SubtitleCue] = []
    @Published var editor: EditDraft?
    @Published var renameDraft: RenameDraft?
    @Published var hasUnsavedEdits = false
    @Published var importDraft: [String: String]?
    @Published var showSettings = false
    @Published var showAgentWizard = false
    @Published var showAgentSetup = false
    @Published var agentHintDismissed = UserDefaults.standard.bool(forKey: "MeetingDesk.agentHintDismissed")
    @Published var appearancePreference = DeskAppearance.loadPreference()
    @Published var agentConnection: [String: Any] = [:]
    private var meetingListTimer: Timer?
    private var listWatch: MeetingListWatch?
    private var watchedRoot = ""
    private var listRefreshInFlight = false
    private var listRefreshPending = false
    @Published var showReview = false
    @Published var handoffNotice: HandoffNotice?
    var active: Process?
    var meeting: Meeting? { meetings.first { $0.id == selected } }
    var repo: String { Bundle.main.object(forInfoDictionaryKey: "MeetingRepo") as? String ?? FileManager.default.currentDirectoryPath }
    var python: String { Bundle.main.object(forInfoDictionaryKey: "MeetingPython") as? String ?? "/usr/bin/python3" }

    func presentNotice(_ text: String) {
        error = nil
        errorDetails = ""
        showErrorDetails = false
        notice = text
    }
    func dismissFailure() {
        error = nil
        errorDetails = ""
        showErrorDetails = false
    }
    func selectMeeting(_ id: String) {
        notice = noticeAfterUserSelectsMeeting(currentNotice: notice, previous: selected, next: id)
        selected = id
        // 完成後若切到別場，水杯不可繼續停在畫面上。
        if transcriptionHoldShouldClear(
            state: transcription,
            selected: selected,
            meetingPresent: meetings.contains(where: { $0.id == transcription.folder }),
            previewReady: false,
            failed: false
        ) {
            clearTranscriptionProgress()
        }
    }
    func reportFailure(_ message: String, action: String) {
        let presented = failurePresentation(message, action: action)
        notice = ""
        showErrorDetails = false
        errorDetails = presented.details
        error = presented.text
    }
    func reportExistingImport(_ message: String) {
        // 會議名稱可能是英文或含斜線，已匯入過的原文不可改寫。
        notice = ""
        showErrorDetails = false
        errorDetails = ""
        error = message
    }

    func cancelTranscription() {
        guard processing else { return }
        transcription.stopping = true
        progress = transcriptionStoppingProgress
        active?.terminate()
    }
    func clearTranscriptionProgress() {
        transcription = .idle
    }
    func call(_ request: [String: Any], failed: ((String) -> Void)? = nil, done: @escaping ([String: Any]) -> Void) {
        guard !busy else { return }
        busy = true
        callGeneration += 1
        let generation = callGeneration
        if processing {
            transcription.generation = generation
            transcription.running = true
            if transcription.folder.isEmpty { transcription.folder = selected ?? "" }
        }
        let process = Process()
        let input = Pipe(), output = Pipe(), errors = Pipe()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = ["-m", "src.desktop"]
        process.currentDirectoryURL = URL(fileURLWithPath: repo)
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONPATH"] = repo
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (environment["PATH"] ?? "/usr/bin:/bin")
        process.environment = environment
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        active = process
        errors.fileHandleForReading.readabilityHandler = { handle in _ = handle.availableData }
        do {
            try process.run()
            input.fileHandleForWriting.write(try JSONSerialization.data(withJSONObject: request))
            try input.fileHandleForWriting.close()
        } catch {
            if let failed = failed { failed(error.localizedDescription) }
            else { self.reportFailure(error.localizedDescription, action: request["action"] as? String ?? "") }
            busy = false
            processing = false
            clearTranscriptionProgress()
            active = nil
            errors.fileHandleForReading.readabilityHandler = nil
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            var buffer = Data()
            var result: [String: Any]?
            while true {
                let data = output.fileHandleForReading.availableData
                if data.isEmpty { break }
                buffer.append(data)
                while let newline = buffer.firstIndex(of: 10) {
                    let line = buffer.prefix(upTo: newline)
                    buffer.removeSubrange(...newline)
                    guard let event = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { continue }
                    if event["type"] as? String == "result" { result = event }
                    if event["type"] as? String == "progress" {
                        let stage = event["stage"] as? String ?? ""
                        let status = event["status"] as? String ?? ""
                        let label = transcriptionStageLabel(stage)
                        let message = event["message"] as? String ?? ""
                        // 百分比與剩餘時間只讀結構化欄位，不從中文 message 拆數字。
                        let percent = deskJSONInt(event["percent"])
                        let remainingMinutes = deskJSONInt(event["remaining_minutes"])
                        DispatchQueue.main.async {
                            guard generation == self.callGeneration, self.busy else { return }
                            let incoming = transcriptionProgressMessage(message: message, stage: stage, fallback: label)
                            // 取消後遲到的 cancelled 事件常帶英文原文，不可蓋掉停止說明。
                            if self.processing && self.transcription.stopping {
                                self.progress = transcriptionVisibleProgress(incoming: incoming, stopping: true)
                                return
                            }
                            if self.processing {
                                self.transcription = applyTranscriptionProgress(
                                    self.transcription,
                                    generation: generation,
                                    stage: stage,
                                    status: status,
                                    message: message,
                                    percent: percent,
                                    remainingMinutes: remainingMinutes
                                )
                                if self.transcription.stopping {
                                    self.progress = transcriptionVisibleProgress(incoming: incoming, stopping: true)
                                    return
                                }
                            }
                            self.progress = transcriptionVisibleProgress(incoming: incoming, stopping: false)
                        }
                    }
                }
            }
            process.waitUntilExit()
            errors.fileHandleForReading.readabilityHandler = nil
            let final = result
            DispatchQueue.main.async {
                guard generation == self.callGeneration else { return }
                let transcriptionCall = ["process", "retranscribe"].contains(request["action"] as? String ?? "")
                let succeeded = final?["ok"] as? Bool == true
                self.busy = false
                self.active = nil
                self.processing = false
                if transcriptionCall, succeeded, !self.transcription.stopping, !self.transcription.folder.isEmpty {
                    // 清單與預覽還沒回來前先維持滿杯，避免閃回待轉錄畫面。
                    self.transcription = holdTranscriptionProgress(self.transcription)
                } else if transcriptionCall || !self.transcription.holding {
                    self.clearTranscriptionProgress()
                }
                if let value = final, value["ok"] as? Bool == true {
                    done(value)
                } else {
                    if self.transcription.holding {
                        self.clearTranscriptionProgress()
                    }
                    if final?["cancelled"] as? Bool == true {
                        self.presentNotice("已取消，音檔已保留。可以稍後繼續。")
                    } else {
                        let message = final?["error"] as? String ?? "背景程式未完成（\(process.terminationStatus)）。請重新開啟工具，或檢查 Python 路徑。"
                        if let existing = final?["existing_meeting"] as? [String: String], let folder = existing["id"] {
                            self.selected = folder
                            self.refresh()
                            if let failed = failed { failed(message) }
                            else { self.reportExistingImport(message) }
                        } else if let failed = failed { failed(message) }
                        else { self.reportFailure(message, action: request["action"] as? String ?? "") }
                    }
                    if transcriptionCall { self.refresh() }
                }
            }
        }
    }

    var showAgentHint: Bool {
        !showAgentWizard && !agentHintDismissed && !agentConnection.isEmpty
            && (agentConnection["status"] as? String) != "已接上"
    }
    func dismissAgentHint() {
        // 關閉底部「還沒接上 AI 助理」提示後要記住，下次開啟不再出現（PR #60）。
        agentHintDismissed = true
        UserDefaults.standard.set(true, forKey: "MeetingDesk.agentHintDismissed")
    }
    func setAppearancePreference(_ preference: DeskAppearancePreference, originInWindow: NSPoint? = nil) {
        // 處理中也可以切換外觀，不影響進行中的工作（PR #63）。
        guard preference != appearancePreference else { return }
        appearancePreference = preference
        DeskAppearance.apply(preference, animated: true, originInWindow: originInWindow)
    }
    func load() {
        ensureMeetingListUpdates()
        call(["action": "environment"]) { value in
            self.settings = value["settings"] as? [String: Any] ?? [:]
            self.checks = value["checks"] as? [[String: Any]] ?? []
            self.profiles = value["profiles"] as? [[String: Any]] ?? []
            self.profile = self.cleanProfile(for: self.meeting, previous: self.profile)
            self.loadNotesFormats()
            self.loadAgentConnection(showWizard: true)
        }
    }
    func cleanProfile(for meeting: Meeting?, previous: String = "") -> String {
        let available = profiles.filter { ($0["available"] as? Bool) == true }.compactMap { $0["key"] as? String }
        return [previous, meeting?.profile ?? "", "builtin-proofread"].first(where: { available.contains($0) }) ?? available.first ?? ""
    }
    func loadAgentConnection(showWizard: Bool = false) {
        call(["action": "agent_connection"]) { value in
            self.agentConnection = value
            if showWizard {
                self.showAgentWizard = value["first_run"] as? Bool == true
                self.refresh()
            }
        }
    }
    func finishAgentWizard() {
        call(["action": "settings", "settings": settings]) { _ in
            self.showAgentWizard = false
            self.loadAgentConnection()
        }
    }
    func refresh() {
        call(["action": "list"]) { value in
            self.meetings = (value["meetings"] as? [[String: Any]] ?? []).map(Meeting.init)
            if let warnings = value["warnings"] as? [String], !warnings.isEmpty { self.notice = warnings.joined(separator: "\n") }
            if let selected = self.selected, !self.meetings.contains(where: { $0.id == selected }) { self.selected = nil }
            if transcriptionHoldShouldClear(
                state: self.transcription,
                selected: self.selected,
                meetingPresent: self.meetings.contains(where: { $0.id == self.transcription.folder }),
                previewReady: false,
                failed: false
            ) {
                self.clearTranscriptionProgress()
            }
            self.readPreview()
        }
    }
    func ensureMeetingListUpdates() {
        if meetingListTimer == nil {
            let timer = Timer(timeInterval: 5, repeats: true) { [weak self] _ in
                self?.refreshMeetingsQuietly()
            }
            RunLoop.main.add(timer, forMode: .common)
            meetingListTimer = timer
        }
        watchMeetingRoot()
    }
    func watchMeetingRoot() {
        let root = ((settings["output_root"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !root.isEmpty else { return }
        let expanded = (root as NSString).expandingTildeInPath
        guard expanded != watchedRoot else { return }
        listWatch?.cancel()
        if let watch = MeetingListWatch(root: expanded, onChange: { [weak self] in self?.refreshMeetingsQuietly() }) {
            listWatch = watch
            watchedRoot = expanded
        } else {
            listWatch = nil
        }
    }
    func meetingSignature(_ rows: [Meeting]) -> String {
        rows.map { "\($0.id)|\($0.status)|\($0.title)|\($0.date)|\($0.prepared)|\($0.corrected)|\($0.cleaned)|\($0.notes)|\($0.reviewed)|\($0.error)" }.joined(separator: "\n")
    }
    func refreshMeetingsQuietly() {
        watchMeetingRoot()
        if busy {
            return
        }
        if listRefreshInFlight {
            listRefreshPending = true
            return
        }
        listRefreshInFlight = true
        let selectedId = selected
        let previous = meeting
        launchQuiet(["action": "list"]) { [weak self] value in
            guard let self = self else { return }
            self.listRefreshInFlight = false
            if let value = value, value["ok"] as? Bool == true {
                let next = (value["meetings"] as? [[String: Any]] ?? []).map(Meeting.init)
                if self.meetingSignature(next) != self.meetingSignature(self.meetings) {
                    self.meetings = next
                    if let selectedId, !next.contains(where: { $0.id == selectedId }) { self.selected = nil }
                    let current = self.meetings.first { $0.id == selectedId }
                    if self.editor == nil, self.selected == selectedId, let current,
                       previous == nil || previous?.status != current.status || previous?.prepared != current.prepared
                        || previous?.corrected != current.corrected || previous?.cleaned != current.cleaned
                        || previous?.notes != current.notes || previous?.reviewed != current.reviewed {
                        self.loadPreviewQuietly()
                    }
                }
            }
            if self.listRefreshPending {
                self.listRefreshPending = false
                self.refreshMeetingsQuietly()
            }
        }
    }
    func loadPreviewQuietly() {
        guard let meeting = meeting, !meeting.needsOrganization else { return }
        let kind = previewKind
        launchQuiet(["action": "preview", "folder": meeting.id, "kind": kind]) { [weak self] value in
            guard let self = self, let value = value, value["ok"] as? Bool == true, self.editor == nil,
                  !self.busy, self.selected == meeting.id, self.previewKind == kind else { return }
            self.preview = value["text"] as? String ?? ""
            self.previewPath = value["path"] as? String ?? ""
            self.previewToken = value["token"] as? String ?? ""
            self.previewEditable = value["editable"] as? Bool ?? false
            self.previewEditError = value["edit_error"] as? String ?? ""
            self.previewCues = (value["cues"] as? [[String: Any]] ?? []).map(SubtitleCue.init)
        }
    }
    func launchQuiet(_ request: [String: Any], done: @escaping ([String: Any]?) -> Void) {
        let process = Process()
        let input = Pipe(), output = Pipe(), errors = Pipe()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = ["-m", "src.desktop"]
        process.currentDirectoryURL = URL(fileURLWithPath: repo)
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONPATH"] = repo
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (environment["PATH"] ?? "/usr/bin:/bin")
        process.environment = environment
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        errors.fileHandleForReading.readabilityHandler = { handle in _ = handle.availableData }
        do {
            try process.run()
            input.fileHandleForWriting.write(try JSONSerialization.data(withJSONObject: request))
            try input.fileHandleForWriting.close()
        } catch {
            errors.fileHandleForReading.readabilityHandler = nil
            DispatchQueue.main.async { done(nil) }
            return
        }
        DispatchQueue.global(qos: .utility).async {
            var buffer = Data()
            var result: [String: Any]?
            while true {
                let data = output.fileHandleForReading.availableData
                if data.isEmpty { break }
                buffer.append(data)
                while let newline = buffer.firstIndex(of: 10) {
                    let line = buffer.prefix(upTo: newline)
                    buffer.removeSubrange(...newline)
                    guard let event = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { continue }
                    if event["type"] as? String == "result" { result = event }
                }
            }
            process.waitUntilExit()
            errors.fileHandleForReading.readabilityHandler = nil
            let final = result
            DispatchQueue.main.async { done(final) }
        }
    }
    func readPreview() {
        preview = ""
        previewPath = ""
        previewEditable = false
        previewToken = ""
        previewCues = []
        previewEditError = ""
        guard let meeting = meeting, !meeting.needsOrganization else {
            if transcription.holding { clearTranscriptionProgress() }
            return
        }
        if meeting.preferredPreviewKind == nil {
            preview = "尚未產生稿件。請先轉錄並整理音檔。"
            if transcription.holding { clearTranscriptionProgress() }
            return
        }
        let kind = previewKind
        if kind == "notes" && !meeting.notes {
            preview = "尚未產生會議記錄。"
            if transcription.holding { clearTranscriptionProgress() }
            return
        }
        let applyPreview: ([String: Any]) -> Void = { value in
            guard self.selected == meeting.id, self.previewKind == kind else { return }
            self.preview = value["text"] as? String ?? ""
            self.previewPath = value["path"] as? String ?? ""
            self.previewToken = value["token"] as? String ?? ""
            self.previewEditable = value["editable"] as? Bool ?? false
            self.previewEditError = value["edit_error"] as? String ?? ""
            self.previewCues = (value["cues"] as? [[String: Any]] ?? []).map(SubtitleCue.init)
            if transcriptionHoldShouldClear(
                state: self.transcription,
                selected: self.selected,
                meetingPresent: true,
                previewReady: true,
                failed: false
            ) {
                self.clearTranscriptionProgress()
            }
        }
        // 轉錄中仍可切到別場會議，預覽改走安靜讀取，避免被 busy 擋住。
        if busy {
            launchQuiet(["action": "preview", "folder": meeting.id, "kind": kind]) { value in
                guard let value, value["ok"] as? Bool == true else {
                    if self.transcription.holding { self.clearTranscriptionProgress() }
                    return
                }
                applyPreview(value)
            }
            return
        }
        call(["action": "preview", "folder": meeting.id, "kind": kind], failed: { message in
            if self.transcription.holding { self.clearTranscriptionProgress() }
            self.reportFailure(message, action: "preview")
        }, done: applyPreview)
    }
    func beginEdit() {
        guard !busy, let meeting = meeting, previewEditable, !previewToken.isEmpty else { return }
        editor = EditDraft(folder: meeting.id, title: meeting.title, kind: previewKind,
                           token: previewToken, text: preview, cues: previewCues)
    }
    func selectRaw(_ filename: String) {
        guard let meeting = meeting else { return }
        call(["action": "select_raw", "folder": meeting.id, "filename": filename]) { _ in
            self.notice = "已選擇逐字稿。現在可以整理這場會議；其他檔案仍留在原資料夾。"
            self.refresh()
        }
    }
    func saveEdit(_ draft: EditDraft, text: String, cues: [SubtitleCue], failed: @escaping (String) -> Void) {
        var request: [String: Any] = ["action": "save_edit", "folder": draft.folder, "kind": draft.kind, "token": draft.token]
        if draft.kind == "srt" {
            request["cues"] = cues.map { ["id": $0.id, "text": $0.text] as [String: Any] }
        } else { request["text"] = text }
        call(request, failed: failed) { result in
            self.hasUnsavedEdits = false
            self.editor = nil
            self.previewKind = result["kind"] as? String ?? draft.kind
            let warning = result["warning"] as? String ?? ""
            self.notice = warning.isEmpty ? "訂正已儲存。原稿與先前版本保留在會議資料夾內。" : warning
            self.refresh()
        }
    }
    func chooseAudio() {
        let panel = NSOpenPanel()
        panel.title = "匯入語音備忘錄或音訊檔"
        panel.allowedContentTypes = ["m4a", "mp3", "wav", "aac", "flac", "aiff", "aif", "mp4", "caf", "ogg"].compactMap { UTType(filenameExtension: $0, conformingTo: .audiovisualContent) }
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url { inspect(url) }
    }
    func inspect(_ url: URL) {
        guard !busy else { presentNotice("請等待目前操作完成，再匯入音檔。"); return }
        call(["action": "inspect", "path": url.path]) { info in
            self.call(["action": "import", "path": url.path,
                       "title": info["title"] as? String ?? url.deletingPathExtension().lastPathComponent,
                       "meeting_time": info["meeting_time"] as? String ?? ""]) { value in
                if let meeting = value["meeting"] as? [String: Any] {
                    self.selected = meeting["id"] as? String
                    self.run()
                }
            }
        }
    }
    func addAudio(_ draft: [String: String]) {
        importDraft = nil
        progress = "保存音檔"
        call(["action": "import", "path": draft["path"] ?? "", "title": draft["title"] ?? "", "meeting_time": draft["meeting_time"] ?? ""]) { value in
            if let meeting = value["meeting"] as? [String: Any] { self.selected = meeting["id"] as? String }
            self.presentNotice("音檔已保存。下一步：按「轉錄並整理」，產生 TXT／SRT。")
            self.refresh()
        }
    }
    func run(retranscribe: Bool = false) {
        guard let selected = selected else { return }
        processing = true
        progress = "準備開始"
        notice = ""
        // 新的轉錄（含重轉、取消後續跑、上次失敗）都從沒有百分比開始。
        transcription = startTranscriptionProgress(folder: selected, generation: callGeneration + 1)
        let transcribedFolder = selected
        call(["action": retranscribe ? "retranscribe" : "process", "folder": selected]) { result in
            let files = result["files"] as? [String: String] ?? [:]
            let next = self.agentConnection["status"] as? String == "已接上" ? "下一步：按「清洗」交給 AI 助理；不清洗、直接使用 TXT／SRT 也可以。" : "下一步：按左側「接上 AI 助理」，才能請助理清洗；也可直接使用 TXT／SRT。"
            let backup = result["backup"] as? String
            self.notice = "轉錄完成。TXT：\(files["raw"] ?? "")　SRT：\(files["srt"] ?? "")。可按資料夾開啟。\(backup.map { "舊稿已備份至：\($0)。" } ?? "")\(next)"
            // 完成時若已切到別場，只更新清單與提示，不可改那場的預覽分頁。
            if transcriptionCompletionResetsPreview(selected: self.selected, transcribedFolder: transcribedFolder) {
                self.previewKind = "prepared"
            }
            self.refresh()
        }
    }
    func deleteMeeting() {
        guard let selected = selected else { return }
        call(["action": "delete_meeting", "folder": selected]) { _ in
            self.selected = nil
            self.notice = "這場會議已刪除。"
            self.refresh()
        }
    }
    func handoff(summary: Bool = false) {
        guard let selected = selected else { return }
        call(["action": "handoff", "folder": selected, "profile": summary ? notesProfile : profile,
              "summary": summary, "notes_format": summary ? notesFormat : "auto"]) { value in
            self.presentHandoff(value, summary: summary)
            self.refresh()
        }
    }
    func loadNotesFormats() {
        call(["action": "list_notes_formats"]) { value in
            self.notesFormats = value["formats"] as? [[String: Any]] ?? []
        }
    }
    func editNotesFormat() {
        let current = notesFormats.first { ($0["key"] as? String) == notesFormat }
        let editable = current?["built_in"] as? Bool == false
        let original = editable ? (current?["key"] as? String ?? "") : ""
        let mode = editable ? "update" : "create"
        call(["action": "suggest_notes_format", "selected": notesFormat, "mode": mode, "edit_key": original]) { value in
            self.notesFormatDraft = NotesFormatDraft(mode: mode, originalKey: original,
                name: value["name"] as? String ?? "", key: value["key"] as? String ?? "",
                description: value["description"] as? String ?? "")
        }
    }
    func deleteNotesFormat() {
        guard let current = notesFormats.first(where: { ($0["key"] as? String) == notesFormat }),
              current["built_in"] as? Bool == false else { return }
        let alert = NSAlert()
        alert.messageText = "刪除這份自訂格式？"
        alert.addButton(withTitle: "刪除")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        call(["action": "delete_notes_format", "key": notesFormat]) { _ in
            self.notesFormat = "auto"
            self.loadNotesFormats()
        }
    }
    func rememberNotesOptions() {
        guard let selected = selected else { return }
        call(["action": "select_notes_options", "folder": selected, "notes_format": notesFormat,
              "profile": notesProfile]) { _ in self.refresh() }
    }
    func presentHandoff(_ value: [String: Any], summary: Bool) {
        guard let instruction = value["agent_instruction"] as? String,
              let path = value["path"] as? String else { return }
        handoffNotice = HandoffNotice(title: summary ? "會議記錄工作準備好了" : "清洗工作準備好了",
                                      instruction: instruction, path: path)
        notice = "下一步：把剪貼簿裡的指令貼給你的 AI 助理。處理完回到這裡匯入結果。"
    }
    @discardableResult func copyHandoffInstruction(_ instruction: String) -> Bool {
        NSPasteboard.general.clearContents()
        return NSPasteboard.general.setString(instruction, forType: .string)
    }
    func finishCleanedImport() {
        previewKind = "cleaned"
        presentNotice("清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。")
        refresh()
    }
    func importCleanJob() {
        guard let selected = selected else { return }
        call(["action": "import_job", "folder": selected]) { _ in
            self.finishCleanedImport()
        }
    }
    func importCleanedFile() {
        guard let selected = selected else { return }
        let panel = NSOpenPanel()
        panel.title = "選擇本機清洗稿 TXT"
        panel.allowedContentTypes = [.plainText]
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            call(["action": "import_cleaned", "folder": selected, "path": url.path]) { _ in
                self.finishCleanedImport()
            }
        }
    }
    func importNotes() {
        guard let selected = selected else { return }
        call(["action": "import_notes", "folder": selected]) { value in
            if (value["meeting"] as? [String: Any])?["notes"] as? Bool == true {
                self.previewKind = "notes"
            }
            self.presentNotice("會議記錄草稿已匯入。請確認內容。這次沒有寫入 Notion。")
            self.refresh()
        }
    }
    func approve() {
        guard let selected = selected else { return }
        call(["action": "review", "folder": selected]) { value in
            let jobError = value["notes_job_error"] as? String ?? ""
            self.notice = value["next_step"] as? String ?? "清洗稿已確認。"
            if !jobError.isEmpty {
                self.reportFailure(jobError, action: "review")
            } else if let notesJob = value["notes_job"] as? [String: Any] {
                self.presentHandoff(notesJob, summary: true)
            }
            self.refresh()
        }
    }
    func reveal() {
        if let selected = selected { NSWorkspace.shared.open(URL(fileURLWithPath: selected)) }
    }
}

private struct NotesFormatView: View {
    @ObservedObject var desk: Desk
    let draft: NotesFormatDraft
    @State private var name: String
    @State private var key: String
    @State private var description: String
    @State private var advanced = false
    @State private var keyEdited = false
    @State private var generation = 0
    @State private var syncedGeneration = 0
    private enum Field { case name, description, key }
    @FocusState private var focusedField: Field?

    init(desk: Desk, draft: NotesFormatDraft) {
        self.desk = desk
        self.draft = draft
        _name = State(initialValue: draft.name)
        _key = State(initialValue: draft.key)
        _description = State(initialValue: draft.description)
    }

    private func syncKey(_ value: String, generation request: Int) {
        guard draft.mode == "create", request == generation, !keyEdited, !desk.busy else { return }
        desk.call(["action": "normalize_notes_format_key", "value": value,
                   "original_key": draft.originalKey], failed: { _ in
            if request == generation {
                key = ""
                syncedGeneration = request
            }
        }) { result in
            if request == generation, !keyEdited {
                key = result["key"] as? String ?? key
                syncedGeneration = request
            }
        }
    }

    var body: some View {
        DeskDialog(title: draft.mode == "update" ? "編輯會議記錄格式" : "新增會議記錄格式",
                   width: 560) {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("格式名稱")
                        .font(.system(size: 12))
                        .foregroundStyle(DeskTheme.secondaryText)
                    TextField("格式名稱", text: $name)
                        .textFieldStyle(.plain)
                        .focused($focusedField, equals: .name)
                        .modifier(DeskFieldChrome(focused: focusedField == .name))
                        .accessibilityLabel("格式名稱")
                        .onChange(of: name) {
                            guard draft.mode == "create", !keyEdited else { return }
                            generation += 1
                            let request = generation
                            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                                syncKey(name, generation: request)
                            }
                        }
                    Text("格式說明")
                        .font(.system(size: 12))
                        .foregroundStyle(DeskTheme.secondaryText)
                    TextEditor(text: $description)
                        .font(.body.monospaced())
                        .scrollContentBackground(.hidden)
                        .frame(minHeight: 180)
                        .focused($focusedField, equals: .description)
                        .modifier(DeskFieldChrome(focused: focusedField == .description))
                        .accessibilityLabel("格式說明")
                    DisclosureGroup("進階", isExpanded: $advanced) {
                        TextField("代號", text: Binding(get: { key }, set: { value in
                            key = value
                            keyEdited = true
                            generation += 1
                        }))
                        .textFieldStyle(.plain)
                        .focused($focusedField, equals: .key)
                        .modifier(DeskFieldChrome(focused: focusedField == .key))
                        .accessibilityLabel("代號")
                    }
                    .foregroundStyle(DeskTheme.text)
                }
            }
            .frame(maxHeight: 420)
        } footer: {
            HStack(spacing: 10) {
                Button("取消") { desk.notesFormatDraft = nil }
                    .buttonStyle(DeskSecondaryButtonStyle(fillsWidth: true))
                Button("儲存") {
                    var request: [String: Any] = ["action": "save_notes_format", "mode": draft.mode,
                                                  "key": draft.mode == "create" && !keyEdited && syncedGeneration != generation ? "" : key,
                                                  "label": name, "description": description]
                    if draft.mode == "update" { request["original_key"] = draft.originalKey }
                    desk.call(request) { result in
                        desk.notesFormatDraft = nil
                        desk.notesFormat = (result["format"] as? [String: Any])?["key"] as? String ?? "auto"
                        desk.loadNotesFormats()
                    }
                }.buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true)).disabled(desk.busy)
            }
        }
        .onChange(of: desk.busy) {
            if !desk.busy && draft.mode == "create" && !keyEdited && syncedGeneration != generation {
                syncKey(name, generation: generation)
            }
        }
    }
}

private func deskAnnounceCopy(success: Bool, failureMessage: String) {
    AccessibilityNotification.Announcement(success ? "已複製" : failureMessage).post()
}

private func deskSetCopied(_ copied: Binding<Bool>, _ value: Bool, reduceMotion: Bool) {
    if reduceMotion { copied.wrappedValue = value }
    else { withAnimation(.easeInOut(duration: 0.18)) { copied.wrappedValue = value } }
}

/// 指令框右上角複製鈕：底色圓角方形，打勾只表示這一次複製成功。
private struct DeskCopyIconButton: View {
    let copied: Bool
    let reduceMotion: Bool
    let accessibilityLabel: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: copied ? "checkmark" : "doc.on.doc")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(copied ? DeskTheme.confirmed : DeskTheme.text)
                .contentTransition(reduceMotion ? .identity : .opacity)
                .frame(width: 28, height: 28)
                .background(DeskTheme.secondaryFill)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibilityLabel)
    }
}

/// 「永遠顯示捲軸」時用舊式捲軸寬度，複製鈕才不會壓住捲軸。
private var deskLegacyScrollerWidth: CGFloat {
    NSScroller.scrollerWidth(for: .regular, scrollerStyle: .legacy)
}

private struct DeskInstructionHeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

/// 等寬指令只在框內捲動；文字固定用較窄寬度，避免留白改變後又重算高度。
private struct DeskInstructionBox: View {
    let text: String
    let copied: Bool
    let reduceMotion: Bool
    let copyLabel: String
    let maxHeight: CGFloat
    let onCopy: () -> Void
    @State private var contentHeight: CGFloat = 0
    @State private var usesLegacyScroller = NSScroller.preferredScrollerStyle == .legacy

    private var needsLegacyScrollerGutter: Bool {
        contentHeight > maxHeight && usesLegacyScroller
    }

    var body: some View {
        ScrollView {
            Text(text)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(DeskTheme.text)
                .lineSpacing(4)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 8)
                .padding(.leading, 12)
                .padding(.bottom, 12)
                .padding(.trailing, 44 + deskLegacyScrollerWidth)
                .background(
                    GeometryReader { geo in
                        Color.clear.preference(key: DeskInstructionHeightKey.self, value: geo.size.height)
                    }
                )
        }
        .frame(maxHeight: maxHeight)
        .background(DeskTheme.fieldFill)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(DeskTheme.hairline, lineWidth: 1)
        )
        .overlay(alignment: .topTrailing) {
            DeskCopyIconButton(copied: copied, reduceMotion: reduceMotion,
                               accessibilityLabel: copyLabel, action: onCopy)
                .padding(.top, 8)
                .padding(.trailing, needsLegacyScrollerGutter ? 8 + deskLegacyScrollerWidth : 8)
        }
        .onPreferenceChange(DeskInstructionHeightKey.self) { contentHeight = $0 }
        .onReceive(NotificationCenter.default.publisher(for: NSScroller.preferredScrollerStyleDidChangeNotification)) { _ in
            usesLegacyScroller = NSScroller.preferredScrollerStyle == .legacy
        }
    }
}

private struct HandoffSheet: View {
    @ObservedObject var desk: Desk
    let handoff: HandoffNotice
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var copied = false
    @State private var copyFailed = false
    @State private var copyGeneration = 0

    private func copyInstruction() {
        copyGeneration += 1
        let generation = copyGeneration
        let success = desk.copyHandoffInstruction(handoff.instruction)
        copyFailed = !success
        deskSetCopied($copied, success, reduceMotion: reduceMotion)
        deskAnnounceCopy(success: success, failureMessage: "請手動複製這段指令，貼給你的 AI 助理就會開始處理。")
        guard success else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
            guard generation == copyGeneration else { return }
            deskSetCopied($copied, false, reduceMotion: reduceMotion)
        }
    }

    var body: some View {
        DeskDialog(title: handoff.title,
                   subtitle: copyFailed ? "請手動複製這段指令，貼給你的 AI 助理就會開始處理。" : "已複製，貼給你的 AI 助理就會開始處理。",
                   width: 480) {
            DeskInstructionBox(text: handoff.instruction, copied: copied, reduceMotion: reduceMotion,
                               copyLabel: "複製指令", maxHeight: 220, onCopy: copyInstruction)
        } footer: {
            HStack(spacing: 10) {
                Button("打開工作資料夾") {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: handoff.path)])
                }
                .buttonStyle(DeskSecondaryButtonStyle(fillsWidth: true))
                Button("知道了") { desk.handoffNotice = nil }
                    .buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true))
                    .keyboardShortcut(.defaultAction)
            }
        }
        .onAppear(perform: copyInstruction)
    }
}

struct ContentView: View {
    @ObservedObject var desk: Desk
    @State private var search = ""
    @State private var targeted = false
    @State private var showRetranscribe = false
    @State private var retranscribeMessage = ""
    @State private var showDelete = false
    @State private var recleaning = false
    @State private var overflowMenuStore = OverflowMenuStore()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage(DeskSidebar.defaultsKey) private var sidebarCollapsed = false
    @State private var trafficLightInset: CGFloat = 0
    @State private var windowIsFullScreen = false
    private var agentConnected: Bool { desk.agentConnection["status"] as? String == "已接上" }
    private var sidebarAnimation: Animation? {
        reduceMotion ? nil : .easeInOut(duration: 0.28)
    }
    private func toggleSidebar() {
        if sidebarCollapsed {
            applySidebarCollapsed(false)
            return
        }
        // 搜尋框若仍是 first responder 就被停用，結束編輯會跟畫面更新打架。
        let resigned = resignSidebarFocusIfNeeded()
        if resigned {
            DispatchQueue.main.async { applySidebarCollapsed(true) }
        } else {
            applySidebarCollapsed(true)
        }
    }
    private func applySidebarCollapsed(_ collapsed: Bool) {
        // 減少動態效果時直接切換，避免側欄寬度動畫（第四批）。
        if let sidebarAnimation {
            withAnimation(sidebarAnimation) { sidebarCollapsed = collapsed }
        } else {
            sidebarCollapsed = collapsed
        }
    }
    private func resignSidebarFocusIfNeeded() -> Bool {
        guard let window = NSApp.keyWindow ?? NSApp.windows.first(where: { $0.isVisible }),
              firstResponderIsInsideSidebar(window) else { return false }
        window.makeFirstResponder(nil)
        return true
    }
    private func firstResponderIsInsideSidebar(_ window: NSWindow) -> Bool {
        guard let content = window.contentView else { return false }
        let view: NSView?
        if let textView = window.firstResponder as? NSTextView, textView.isFieldEditor {
            view = textView.superview ?? textView
        } else {
            view = window.firstResponder as? NSView
        }
        guard let view else { return false }
        let frame = view.convert(view.bounds, to: content)
        return frame.maxX > 0 && frame.minX < DeskSidebar.expandedWidth
    }
    var body: some View {
        ZStack(alignment: .bottom) {
            HStack(spacing: 0) {
                // 側欄保持存在，只把寬度收到 0 並裁切，收合再展開才不會重建清單與捲動位置。
                sidebar
                    .frame(width: DeskSidebar.expandedWidth, alignment: .leading)
                    .frame(width: sidebarCollapsed ? 0 : DeskSidebar.expandedWidth, alignment: .leading)
                    .clipped()
                    .allowsHitTesting(!sidebarCollapsed)
                    .accessibilityHidden(sidebarCollapsed)
                    .disabled(sidebarCollapsed)
                Group {
                    if let meeting = desk.meeting { detail(meeting) } else { welcome }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(DeskTheme.card)
                .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                .padding(.leading, sidebarCollapsed ? 10 : 0)
                .padding(.top, 10)
                .padding(.trailing, 10)
                .padding(.bottom, 10)
            }
            .animation(sidebarAnimation, value: sidebarCollapsed)
            if desk.showAgentHint || !desk.notice.isEmpty {
                floatingNotices
            }
        }
        .background(DeskTheme.sidebarGradient)
        .background(MeetingDeskWindowChrome())
        .background(WindowChromeMetrics(trafficLightInset: $trafficLightInset, isFullScreen: $windowIsFullScreen, collapsed: sidebarCollapsed))
        .ignoresSafeArea(edges: .top) // 讓「Meeting Desk」與紅黃綠燈同一列，上方不留空白（PR #60）。
        .frame(minWidth: 1000, minHeight: 680)
        .tint(DeskTheme.primaryFill)
        .overlay {
            if targeted {
                DeskTheme.dropFill
                    .overlay(
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .strokeBorder(DeskTheme.dropBorder, lineWidth: 3)
                            .padding(14)
                    )
                    .overlay(
                        VStack(spacing: 14) {
                            Image(systemName: "waveform")
                                .font(.system(size: 36, weight: .light))
                                .foregroundStyle(DeskTheme.progressDone)
                            Text("放開以開始轉錄")
                                .font(.system(size: 18, weight: .semibold))
                                .foregroundStyle(DeskTheme.text)
                        }
                    )
                    .ignoresSafeArea()
                    .allowsHitTesting(false)
            }
        }
        .onDrop(of: [UTType.fileURL.identifier], isTargeted: $targeted) { providers in
            guard !desk.busy, let first = providers.first else { return false }
            first.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                var url: URL?
                if let data = item as? Data { url = URL(dataRepresentation: data, relativeTo: nil) }
                else if let value = item as? URL { url = value }
                if let url = url { DispatchQueue.main.async { desk.inspect(url) } }
            }
            return true
        }
        .onAppear {
            DeskAppearance.applyStoredPreference()
            desk.load()
        }
        .onChange(of: desk.selected) {
            recleaning = false
            desk.profile = desk.cleanProfile(for: desk.meeting)
            desk.notesFormat = desk.meeting?.notesFormat ?? "auto"
            desk.notesProfile = desk.meeting?.notesProfile ?? ""
            desk.previewKind = desk.meeting?.preferredPreviewKind ?? "prepared"
            desk.readPreview()
        }
        .onChange(of: desk.notesFormat) { desk.rememberNotesOptions() }
        .onChange(of: desk.notesProfile) { desk.rememberNotesOptions() }
        .onChange(of: desk.previewKind) { desk.readPreview() }
        .onChange(of: desk.notice) {
            if !desk.notice.isEmpty {
                AccessibilityNotification.Announcement(desk.notice).post()
            }
        }
        .onChange(of: desk.error) {
            if let message = desk.error, !message.isEmpty {
                AccessibilityNotification.Announcement("操作未完成。\(message)").post()
            }
        }
        .background(DeskFailureHost(desk: desk))
        .sheet(isPresented: Binding(get: { desk.importDraft != nil }, set: { if !$0 { desk.importDraft = nil } })) {
            ImportView(desk: desk, draft: desk.importDraft ?? [:])
        }
        .sheet(isPresented: $desk.showSettings) { SettingsView(desk: desk) }
        .sheet(isPresented: $desk.showAgentSetup) {
            DeskDialog(title: "接上 AI 助理",
                       subtitle: "把下面的設定貼給 AI 助理，它會接上這台電腦的 Meeting Desk。可略過，不影響轉錄。",
                       width: 480) {
                AgentSetupContent(desk: desk)
            } footer: {
                HStack {
                    Spacer()
                    Button("關閉") { desk.showAgentSetup = false }
                        .buttonStyle(DeskPrimaryButtonStyle())
                        .keyboardShortcut(.defaultAction)
                }
            }
        }
        .sheet(isPresented: $desk.showAgentWizard) {
            DeskDialog(title: "接上 AI 助理",
                       subtitle: "接上後，轉錄完就能請助理清洗。也可以稍後再做。",
                       width: 480) {
                AgentSetupContent(desk: desk)
            } footer: {
                HStack {
                    Spacer()
                    Button("略過") { desk.finishAgentWizard() }
                        .buttonStyle(DeskSecondaryButtonStyle())
                    Button("完成，開始使用") { desk.finishAgentWizard() }
                        .buttonStyle(DeskPrimaryButtonStyle())
                }
            }
        }
        .sheet(item: $desk.editor) { draft in TranscriptEditor(desk: desk, draft: draft) }
        .sheet(item: $desk.renameDraft) { draft in RenameMeetingView(desk: desk, draft: draft) }
        .sheet(item: $desk.notesFormatDraft) { draft in NotesFormatView(desk: desk, draft: draft) }
        .sheet(item: $desk.handoffNotice) { handoff in
            HandoffSheet(desk: desk, handoff: handoff)
        }
        .alert("確認清洗稿內容", isPresented: $desk.showReview) {
            Button("已對照確認") { desk.approve() }
            Button("繼續檢查", role: .cancel) {}
        } message: {
            Text("請先對照原始／預清洗稿：開頭與結尾、議題、實質問答、數字和技術細節仍完整，未新增摘要或捏造內容，不確定的詞彙有標示。長度檢查本身不能代替內容檢查。")
        }
        .alert("用目前模型重新轉錄？", isPresented: $showRetranscribe) {
            Button("備份並重新轉錄") { desk.run(retranscribe: true) }
            Button("取消", role: .cancel) {}
        } message: { Text(retranscribeMessage) }
        .alert("刪除這場會議？", isPresented: $showDelete) {
            Button("刪除會議", role: .destructive) { desk.deleteMeeting() }
            Button("取消", role: .cancel) {}
        } message: { Text("會刪除這場會議資料夾內的音檔副本、逐字稿、訂正稿、清洗稿、備份和筆記。無法復原。") }
    }
    var sidebar: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Color.clear.frame(width: 62, height: 12)
                Text("Meeting Desk")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(DeskTheme.text)
                Spacer(minLength: 0)
            }
            .padding(.top, 6) // 側欄「Meeting Desk」上移約 8 點，與紅黃綠燈對齊（PR #63）。
            .background(WindowDragHandle())
            TextField("搜尋會議", text: $search)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(DeskTheme.searchFill)
                .clipShape(Capsule())
                .overlay(Capsule().strokeBorder(DeskTheme.hairline, lineWidth: 1))
            HStack {
                Text("會議資料庫").font(.system(size: 11, weight: .semibold)).foregroundStyle(DeskTheme.secondaryText)
                Spacer()
                Text("\(desk.meetings.count)").font(.system(size: 11)).foregroundStyle(DeskTheme.secondaryText)
                Button(action: desk.refresh) { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.plain)
                    .foregroundStyle(DeskTheme.secondaryText)
                    .disabled(desk.busy)
                    .accessibilityLabel("重新整理")
                    .help("重新整理")
            }
            ScrollView {
                LazyVStack(spacing: 6) {
                    ForEach(desk.meetings.filter { search.isEmpty || ($0.title + $0.date).localizedCaseInsensitiveContains(search) }) { meeting in
                        Button { desk.selectMeeting(meeting.id) } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                Text(meeting.title)
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(DeskTheme.text)
                                    .lineLimit(2)
                                HStack(spacing: 5) {
                                    Image(systemName: meeting.reviewed ? "checkmark.circle.fill" : "doc.text")
                                        .font(.system(size: 10))
                                    Text(sidebarDateLabel(meeting.date) + " · " + meeting.status)
                                        .font(.system(size: 11))
                                }
                                .foregroundStyle(DeskTheme.secondaryText)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 9)
                            .background(desk.selected == meeting.id ? DeskTheme.selectedMeeting : Color.clear)
                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        // 轉錄中仍可點別場會議；其他忙碌操作維持不能切換。
                        .disabled(desk.busy && !desk.processing)
                    }
                }
            }
            Spacer(minLength: 8)
            VStack(alignment: .leading, spacing: 8) {
                if agentConnected {
                    Button {
                        desk.showAgentSetup = true
                        desk.loadAgentConnection()
                    } label: {
                        HStack(spacing: 6) {
                            Text("AI 助理")
                            Circle().fill(DeskTheme.connectedDot).frame(width: 7, height: 7)
                            Text("已接上")
                            Spacer(minLength: 0)
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(DeskTheme.text)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                    }
                    .buttonStyle(.plain)
                    .disabled(desk.busy)
                    .accessibilityLabel("AI 助理已接上")
                } else {
                    Button {
                        desk.showAgentSetup = true
                        desk.loadAgentConnection()
                    } label: {
                        Text("接上 AI 助理")
                            .font(.system(size: 12, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true))
                    .frame(maxWidth: .infinity)
                    .disabled(desk.busy)
                }
                Button { desk.showSettings = true } label: {
                    HStack {
                        Label("本機設定", systemImage: "gearshape")
                        Spacer()
                        Text("\(transcriptionLanguageLabel(desk.settings)) · \(desk.settings["model"] as? String ?? "medium")")
                            .foregroundStyle(DeskTheme.secondaryText)
                    }
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.text)
                }
                .buttonStyle(.plain)
                .disabled(desk.busy)
                AppearanceSwitcher(desk: desk)
                Label("音訊留在這台 Mac", systemImage: "internaldrive")
                    .font(.system(size: 10))
                    .foregroundStyle(DeskTheme.secondaryText)
            }
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 16)
        .frame(width: 242)
        .background(DeskTheme.sidebarGradient)
    }
    var welcome: some View {
        VStack(spacing: 0) {
            topBar(meeting: nil)
            if desk.busy {
                // 首頁匯入後清單可能還沒出現新會議，進度與取消不能只放在操作列（PR #60）。
                busyProgressBar
                    .padding(.horizontal, 22)
                    .padding(.bottom, 12)
            }
            VStack(spacing: 18) {
                Spacer()
                Text("讓每場討論，留下完整記錄。")
                    .font(.system(size: 13))
                    .foregroundStyle(DeskTheme.secondaryText)
                Image(systemName: "waveform")
                    .font(.system(size: 42, weight: .light))
                    .foregroundStyle(DeskTheme.progressDone)
                Text("把錄音拖進來，從這裡開始。")
                    .font(.system(size: 24, weight: .medium))
                    .foregroundStyle(DeskTheme.text)
                Text("語音備忘錄的 m4a 可直接匯入。\n不用先搬到 Transcripts，也不用記指令。")
                    .multilineTextAlignment(.center)
                    .font(.system(size: 14))
                    .foregroundStyle(DeskTheme.secondaryText)
                    .lineSpacing(6)
                Button("選擇音訊檔案", action: desk.chooseAudio)
                    .buttonStyle(DeskPrimaryButtonStyle(large: true))
                    .disabled(desk.busy)
                HStack(spacing: 28) {
                    Label("保留原始錄音", systemImage: "doc.on.doc")
                    Label("中斷後可續跑", systemImage: "arrow.clockwise")
                    Label("LLM 交接", systemImage: "arrow.up.doc")
                }
                .font(.system(size: 11))
                .foregroundStyle(DeskTheme.secondaryText)
                .padding(.top, 10)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
    func nextStepText(_ meeting: Meeting) -> String {
        !meeting.prepared ? "轉錄並整理，產生 TXT／SRT" : meeting.cleaned && !meeting.reviewed ? "對照清洗稿並確認" : meeting.reviewed ? meeting.nextStep : desk.agentConnection["status"] as? String != "已接上" ? "按左側「接上 AI 助理」，才能請助理清洗" : meeting.cleanHandoff ? "把剪貼簿裡的指令貼給你的 AI 助理，完成後匯入清洗稿" : "按清洗交給 AI 助理；也可直接使用 TXT／SRT"
    }
    func progressInfo(_ meeting: Meeting) -> (filled: Int, partial: Bool, label: String, confirmed: Bool, secondFill: Double?) {
        if transcriptionMeterVisible(desk.transcription, meetingId: meeting.id) {
            if desk.transcription.stopping {
                return (1, true, "轉錄與預清洗 2 / 4", false, nil)
            }
            let fill = transcriptionMeterSecondFill(desk.transcription, meetingId: meeting.id)
            return (1, fill == nil, "轉錄與預清洗 2 / 4", false, fill)
        }
        if meeting.reviewed { return (4, false, "內容已由你確認", true, nil) }
        if meeting.cleaned { return (3, false, "內容確認 4 / 4", false, nil) }
        if meeting.prepared { return (2, false, "LLM 清洗 3 / 4", false, nil) }
        return (1, false, "轉錄與預清洗 2 / 4", false, nil)
    }
    @ViewBuilder func topBar(meeting: Meeting?) -> some View {
        HStack(alignment: .center, spacing: 10) {
            SidebarToggleButton(collapsed: sidebarCollapsed, action: toggleSidebar)
                .frame(width: 22, height: 22)
            if let meeting {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(meeting.title)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(DeskTheme.text)
                            .lineLimit(1)
                            .textSelection(.enabled)
                        Button { desk.renameDraft = RenameDraft(folder: meeting.id, title: meeting.title) } label: {
                            Image(systemName: "pencil")
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(DeskTheme.secondaryText)
                        .help("修改會議名稱")
                        .accessibilityLabel("修改會議名稱")
                        .disabled(desk.busy)
                    }
                    Text(meeting.date + "  ·  " + meeting.status)
                        .font(.system(size: 11))
                        .foregroundStyle(DeskTheme.secondaryText)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                HStack(spacing: 0) {
                    meetingOverflowMenu(meeting)
                    Rectangle().fill(DeskTheme.hairline).frame(width: 1, height: 16)
                    Button(action: desk.reveal) {
                        Label("資料夾", systemImage: "folder")
                            .font(.system(size: 12))
                    }
                    .buttonStyle(.plain)
                    .padding(.horizontal, 10)
                    .help("資料夾")
                }
                .padding(.vertical, 5)
                .background(DeskTheme.secondaryFill)
                .clipShape(Capsule())
            } else {
                Spacer()
            }
            Button(action: desk.chooseAudio) { Label("匯入音檔", systemImage: "plus") }
                .buttonStyle(DeskSecondaryButtonStyle())
                .disabled(desk.busy)
        }
        .padding(.leading, 22 + ((sidebarCollapsed && !windowIsFullScreen) ? trafficLightInset : 0))
        .padding(.trailing, 22)
        .padding(.top, 16)
        .padding(.bottom, 10)
        .background(WindowDragHandle())
    }
    func detail(_ meeting: Meeting) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            topBar(meeting: meeting)
            if meeting.needsOrganization {
                if desk.busy {
                    busyProgressBar
                        .padding(.horizontal, 22)
                        .padding(.bottom, 12)
                }
                organizePane(meeting)
            } else {
                VStack(spacing: 0) {
                    actionBar(meeting)
                        .padding(.bottom, 12)
                    if !hidesPreviewChrome(meeting: meeting, transcription: desk.transcription) {
                        previewTabs(meeting)
                            .padding(.bottom, 8)
                        if !desk.previewEditError.isEmpty {
                            Text(desk.previewEditError).font(.caption).foregroundStyle(.orange)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        if desk.previewKind == "srt" {
                            Label("時間碼已鎖定，僅可訂正字幕文字", systemImage: "lock.fill")
                                .font(.caption)
                                .foregroundStyle(DeskTheme.secondaryText)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.bottom, 6)
                        }
                    }
                    previewBody(meeting)
                        .modifier(PreviewTabFade(kind: desk.previewKind))
                    Text("清洗與摘要分開處理 · 原始逐字稿保留 · Notion 尚未自動發布")
                        .font(.system(size: 10))
                        .foregroundStyle(DeskTheme.secondaryText)
                        .padding(.vertical, 10)
                        .opacity(hidesPreviewChrome(meeting: meeting, transcription: desk.transcription) ? 0 : 1)
                        .accessibilityHidden(hidesPreviewChrome(meeting: meeting, transcription: desk.transcription))
                }
                .frame(maxWidth: 720) // 操作列與內文置中並限制寬度（PR #60）。
                .frame(maxWidth: .infinity)
                .padding(.horizontal, 22)
            }
        }
    }
    func organizePane(_ meeting: Meeting) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(meeting.organizationMessage)
                .font(.system(size: 14))
                .foregroundStyle(DeskTheme.text)
                .textSelection(.enabled)
            if meeting.rawCandidates.count == 1, let filename = meeting.rawCandidates.first {
                // 只有一份候選時才突出；多份時不預設其中一份（PR #59）。
                Button("處理「\(filename)」") { desk.selectRaw(filename) }
                    .buttonStyle(DeskPrimaryButtonStyle())
                    .disabled(desk.busy)
            } else {
                ForEach(meeting.rawCandidates, id: \.self) { filename in
                    Button("處理「\(filename)」") { desk.selectRaw(filename) }
                        .buttonStyle(DeskSecondaryButtonStyle())
                        .disabled(desk.busy)
                }
            }
            if meeting.rawCandidates.count > 1 {
                Text("拆成兩場：請在 Finder 建立另一個會議資料夾，把另一份逐字稿及同名的字幕、音訊移入。請先確認每份檔案的對應關係；Meeting Desk 不會自動搬移或刪除檔案。")
                    .font(.caption).foregroundStyle(DeskTheme.secondaryText)
            } else if meeting.rawCandidates.isEmpty {
                Text("請檢查資料夾裡的來源設定與錄音檔案。Meeting Desk 不會自動搬移或刪除檔案。")
                    .font(.caption).foregroundStyle(DeskTheme.secondaryText)
            }
            Spacer()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(28)
    }
    func actionBar(_ meeting: Meeting) -> some View {
        let progress = progressInfo(meeting)
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                progressMeter(progress)
                actionBarMessage(meeting)
                actionBarControls(meeting)
            }
            if !meeting.error.isEmpty && !desk.busy {
                Text(meeting.error)
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.danger)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if meetingActionStage(meeting) == .pendingNotes && !recleaning && !desk.busy {
                pendingNotesOptions
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading) // 待清洗說明會折行，固定最小高度避免切換階段時內容跳動（PR #60）。
        .background(DeskTheme.actionBar)
        .background(.ultraThinMaterial)
        .clipShape(RoundedRectangle(cornerRadius: meetingActionStage(meeting) == .pendingNotes && !recleaning ? 16 : 22, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: meetingActionStage(meeting) == .pendingNotes && !recleaning ? 16 : 22, style: .continuous)
                .strokeBorder(DeskTheme.hairline, lineWidth: 1)
        )
    }
    @ViewBuilder func actionBarMessage(_ meeting: Meeting) -> some View {
        // 處理中要蓋過重新清洗，否則進度與「取消轉錄」會被藏起來（PR #60）。
        if transcriptionHoldKeepsActionBar(desk.transcription, meetingId: meeting.id) {
            Text("轉錄中")
                .font(.system(size: 12))
                .foregroundStyle(DeskTheme.text)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
        } else if desk.busy {
            if desk.processing && desk.transcription.folder == meeting.id {
                // 內容區已有階段或剩餘時間，操作列只留「轉錄中」；取消後仍顯示停止說明。
                Text(desk.transcription.stopping ? desk.progress : "轉錄中")
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.text)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else if desk.processing {
                Text("下一步：\(nextStepText(meeting))")
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text("處理中…")
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.text)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        } else if recleaning {
            Text("重新清洗")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(DeskTheme.text)
            Spacer(minLength: 8)
        } else {
            Text("下一步：\(nextStepText(meeting))")
                .font(.system(size: 12))
                .foregroundStyle(DeskTheme.secondaryText)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
    @ViewBuilder func actionBarControls(_ meeting: Meeting) -> some View {
        if transcriptionHoldKeepsActionBar(desk.transcription, meetingId: meeting.id) {
            EmptyView()
        } else if desk.busy {
            if desk.processing && desk.transcription.folder == meeting.id && !desk.transcription.stopping {
                Button("取消轉錄") { desk.cancelTranscription() }
                    .buttonStyle(DeskSecondaryButtonStyle())
            }
        } else if recleaning {
            cleanProfilePicker()
            Button("取消") { recleaning = false }
                .buttonStyle(DeskSecondaryButtonStyle())
            Button("清洗") {
                recleaning = false
                desk.handoff()
            }
            .buttonStyle(DeskPrimaryButtonStyle())
            .disabled(!meeting.prepared || desk.profile.isEmpty)
        } else {
            meetingStageActions(meeting)
        }
    }
    var busyProgressBar: some View {
        HStack(alignment: .center, spacing: 12) {
            ProgressView().controlSize(.small)
            Text(desk.processing ? desk.progress : "處理中…")
                .font(.system(size: 12))
                .foregroundStyle(DeskTheme.text)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
            if desk.processing && !desk.transcription.stopping {
                Button("取消轉錄") { desk.cancelTranscription() }
                    .buttonStyle(DeskSecondaryButtonStyle())
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading)
        .background(DeskTheme.actionBar)
        .background(.ultraThinMaterial)
        .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .strokeBorder(DeskTheme.hairline, lineWidth: 1)
        )
    }
    var pendingNotesOptions: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                notesFormatPicker()
                Spacer(minLength: 0)
            }
            HStack {
                notesProfilePicker()
                Spacer(minLength: 0)
            }
        }
        .font(.system(size: 12))
        .disabled(desk.busy)
    }
    func progressMeter(_ progress: (filled: Int, partial: Bool, label: String, confirmed: Bool, secondFill: Double?)) -> some View {
        HStack(spacing: 8) {
            HStack(spacing: 4) {
                ForEach(0..<4, id: \.self) { index in
                    if index == 1, let fill = progress.secondFill {
                        ZStack(alignment: .leading) {
                            Capsule().fill(DeskTheme.progressTodo)
                            Capsule()
                                .fill(DeskTheme.progressDone)
                                .frame(width: max(0, 18 * min(max(fill, 0), 1)))
                        }
                        .frame(width: 18, height: 5)
                        .clipShape(Capsule())
                    } else {
                        Capsule()
                            .fill(segmentColor(index: index, filled: progress.filled, partial: progress.partial))
                            .frame(width: 18, height: 5)
                    }
                }
            }
            Text(progress.label)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(progress.confirmed ? DeskTheme.confirmed : DeskTheme.secondaryText)
                .lineLimit(1)
                .fixedSize()
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(progress.label)
    }
    func segmentColor(index: Int, filled: Int, partial: Bool) -> Color {
        if index < filled { return DeskTheme.progressDone }
        if partial && index == filled { return DeskTheme.progressDone.opacity(0.45) }
        return DeskTheme.progressTodo
    }
    func previewTabs(_ meeting: Meeting) -> some View {
        HStack(spacing: 10) {
            Spacer(minLength: 0)
            HStack(spacing: 4) {
                previewTab("原始稿", "raw")
                previewTab("預清洗稿", "prepared")
                if meeting.corrected { previewTab("人工訂正", "corrected") }
                previewTab("清洗稿", "cleaned")
                previewTab("會議記錄", "notes", enabled: meeting.notes, help: meeting.notes ? "" : "尚未產生會議記錄")
                previewTab("時間軸", "srt")
            }
            .padding(4)
            .background(DeskTheme.actionBar)
            .clipShape(Capsule())
            .overlay(Capsule().strokeBorder(DeskTheme.hairline, lineWidth: 1))
            .disabled(desk.busy)
            Spacer(minLength: 0)
            Button(action: desk.beginEdit) { Label("編輯文字", systemImage: "square.and.pencil") }
                .buttonStyle(DeskSecondaryButtonStyle())
                .disabled(desk.busy || !desk.previewEditable)
            Button {
                if !desk.previewPath.isEmpty { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: desk.previewPath)]) }
            } label: { Image(systemName: "folder") }
            .buttonStyle(.plain)
            .foregroundStyle(DeskTheme.secondaryText)
            .disabled(desk.previewPath.isEmpty)
            .help("在 Finder 顯示檔案")
            .accessibilityLabel("在 Finder 顯示檔案")
        }
    }
    func previewTab(_ title: String, _ kind: String, enabled: Bool = true, help: String = "") -> some View {
        Button(title) { desk.previewKind = kind }
            .buttonStyle(.plain)
            .font(.system(size: 12, weight: desk.previewKind == kind ? .semibold : .regular))
            .foregroundStyle(enabled ? DeskTheme.text : DeskTheme.secondaryText.opacity(0.55))
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(desk.previewKind == kind ? DeskTheme.selectedTab : Color.clear)
            .clipShape(Capsule())
            .disabled(!enabled || desk.busy)
            .help(help)
            .accessibilityAddTraits(desk.previewKind == kind ? .isSelected : [])
    }
    @ViewBuilder func previewBody(_ meeting: Meeting) -> some View {
        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        Group {
            if transcriptionGlassVisible(desk.transcription, meetingId: meeting.id) {
                TranscriptionProgressPane(state: desk.transcription)
                    .transition(.opacity)
            } else if meetingActionStage(meeting) == .pendingTranscription {
                PendingTranscriptionPlaceholder()
            } else {
                previewTranscriptBody(meeting)
                    .transition(.opacity)
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.32), value: desk.transcription.showsGlass)
    }
    func previewTranscriptBody(_ meeting: Meeting) -> some View {
        let notesDocument = desk.previewKind == "notes" ? parseMeetingNotesMarkdown(desk.preview) : nil
        return ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                // 會議記錄若已有 # 標題，就不再疊一個同樣大的「會議記錄」（PR #62）。
                if notesDocument?.title == nil {
                    Text(previewKindTitle(desk.previewKind == "notes" && meeting.notes ? "notes" : desk.previewKind))
                        .font(.system(size: 22, weight: .semibold))
                        .foregroundStyle(DeskTheme.text)
                }
                if desk.previewKind == "srt", !desk.previewCues.isEmpty {
                    // 時間軸直接用既有 previewCues，不再解析一次 SRT（PR #60）。
                    // 長會議有上千段字幕，只排出看得到的部分。
                    LazyVStack(alignment: .leading, spacing: 10) {
                        ForEach(desk.previewCues) { cue in
                            HStack(alignment: .top, spacing: 16) {
                                Text(cueRangeLabel(cue.time))
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(DeskTheme.secondaryText)
                                    .frame(width: 168, alignment: .leading)
                                    .textSelection(.enabled)
                                Text(cue.text)
                                    .font(.system(size: 14))
                                    .foregroundStyle(DeskTheme.text)
                                    .lineSpacing(6)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                    }
                    .padding(.leading, 18)
                } else if desk.previewKind == "notes" {
                    // 只有會議記錄分頁做 Markdown 排版；其他分頁維持原本純文字（PR #62）。
                    MeetingNotesView(markdown: desk.preview)
                } else {
                    TranscriptText(text: desk.preview, label: previewKindTitle(desk.previewKind))
                        .padding(.leading, 18)
                        .frame(maxWidth: 640, alignment: .leading)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 8)
            .padding(.bottom, 16)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
    var floatingNotices: some View {
        // 通知對齊右側內容卡片，並顯示全文，避免截掉「下一步」（PR #60）。
        HStack(alignment: .bottom, spacing: 0) {
            Color.clear.frame(width: sidebarCollapsed ? 0 : DeskSidebar.expandedWidth).allowsHitTesting(false)
                .animation(sidebarAnimation, value: sidebarCollapsed)
            VStack(spacing: 8) {
                if desk.showAgentHint {
                    floatingNotice(
                        title: "還沒接上 AI 助理",
                        message: "轉錄可以先用。要讓助理清洗逐字稿時，按左側「接上 AI 助理」。這一步可稍後再做。",
                        actionTitle: "接上 AI 助理",
                        action: { desk.showAgentSetup = true },
                        dismiss: { desk.dismissAgentHint() }
                    )
                }
                if !desk.notice.isEmpty {
                    floatingNotice(
                        title: nil,
                        message: desk.notice,
                        actionTitle: nil,
                        action: nil,
                        dismiss: { desk.notice = "" }
                    )
                }
            }
            .padding(.horizontal, 24)
            .padding(.bottom, 18)
            .frame(maxWidth: .infinity)
        }
    }
    func floatingNotice(title: String?, message: String, actionTitle: String?, action: (() -> Void)?, dismiss: @escaping () -> Void) -> some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                if let title {
                    Text(title).font(.system(size: 12, weight: .semibold)).foregroundStyle(DeskTheme.text)
                }
                Text(message)
                    .font(.system(size: 12))
                    .foregroundStyle(DeskTheme.secondaryText)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(DeskPrimaryButtonStyle())
            }
            Button(action: dismiss) { Image(systemName: "xmark") }
                .buttonStyle(.plain)
                .foregroundStyle(DeskTheme.secondaryText)
                .accessibilityLabel(title == nil ? "關閉提示" : "關閉提示")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(DeskTheme.toast)
        .background(.ultraThinMaterial)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(DeskTheme.hairline, lineWidth: 1))
        .shadow(color: Color.black.opacity(0.08), radius: 12, y: 4)
        .frame(maxWidth: 560)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(title == nil ? message : "\(title ?? "")。\(message)")
    }
    func requestRetranscribe(_ meeting: Meeting) {
        desk.call(["action": "retranscribe_warning", "folder": meeting.id]) { value in
            retranscribeMessage = value["message"] as? String ?? "會備份舊稿後重新轉錄。"
            showRetranscribe = true
        }
    }
    var selectedNotesFormatIsCustom: Bool {
        desk.notesFormats.first(where: { ($0["key"] as? String) == desk.notesFormat })?["built_in"] as? Bool == false
    }
    func cleanProfilePicker() -> some View {
        Picker("清洗選項", selection: $desk.profile) {
            Text(desk.profiles.isEmpty ? "尚未設定提示詞" : "選擇提示詞").tag("")
            ForEach(desk.profiles.indices, id: \.self) { i in
                Text(desk.profiles[i]["label"] as? String ?? "").tag(desk.profiles[i]["key"] as? String ?? "")
            }
        }.frame(maxWidth: 240)
    }
    func notesFormatPicker() -> some View {
        Picker("會議記錄格式", selection: $desk.notesFormat) {
            ForEach(desk.notesFormats.indices, id: \.self) { i in
                Text(desk.notesFormats[i]["label"] as? String ?? "").tag(desk.notesFormats[i]["key"] as? String ?? "")
            }
        }.frame(maxWidth: 310)
    }
    func notesProfilePicker() -> some View {
        Picker("背景提示詞（選用）", selection: $desk.notesProfile) {
            Text("不使用").tag("")
            ForEach(desk.profiles.indices, id: \.self) { i in
                if (desk.profiles[i]["key"] as? String) != "builtin-proofread" && (desk.profiles[i]["available"] as? Bool) == true {
                    Text(desk.profiles[i]["label"] as? String ?? "").tag(desk.profiles[i]["key"] as? String ?? "")
                }
            }
        }.frame(maxWidth: 310)
    }
    func meetingOverflowMenu(_ meeting: Meeting) -> some View {
        OverflowMenuButton(store: overflowMenuStore) {
            overflowNSMenu(meeting)
        }
        .frame(width: 28, height: 22)
        .help("更多操作")
        .accessibilityLabel("更多操作")
    }
    func overflowNSMenu(_ meeting: Meeting) -> NSMenu {
        // 這個階段用不到的操作仍要找得到；刪除會議固定在最下方並用分隔線隔開（PR #59）。
        overflowMenuStore.targets.removeAll()
        let menu = NSMenu()
        menu.autoenablesItems = false
        let stage = meetingActionStage(meeting)
        if stage != .organize {
            if meeting.raw {
                addMenuItem(menu, "用目前模型重新轉錄", enabled: !desk.busy) { requestRetranscribe(meeting) }
            }
            switch stage {
            case .pendingTranscription, .pendingPrepare:
                addCleanProfileSubmenu(menu)
                addMenuItem(menu, "清洗", enabled: meeting.prepared && !desk.profile.isEmpty && !desk.busy) { beginReclean() }
                addMenuItem(menu, "匯入清洗工作結果", enabled: meeting.prepared && !desk.busy, help: "從 AI 助理寫入的清洗工作結果匯入") { desk.importCleanJob() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
            case .pendingClean:
                addMenuItem(menu, "匯入清洗工作結果", enabled: meeting.prepared && !desk.busy, help: "從 AI 助理寫入的清洗工作結果匯入") { desk.importCleanJob() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
            case .waitingCleanImport:
                addCleanProfileSubmenu(menu)
                addMenuItem(menu, "清洗", enabled: meeting.prepared && !desk.profile.isEmpty && !desk.busy) { beginReclean() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
            case .pendingReview:
                addCleanProfileSubmenu(menu)
                addMenuItem(menu, "清洗", enabled: meeting.prepared && !desk.profile.isEmpty && !desk.busy) { beginReclean() }
                addMenuItem(menu, "匯入清洗工作結果", enabled: meeting.prepared && !desk.busy, help: "從 AI 助理寫入的清洗工作結果匯入") { desk.importCleanJob() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
            case .pendingNotes:
                addMenuItem(menu, "清洗", enabled: meeting.prepared && !desk.profile.isEmpty && !desk.busy) { beginReclean() }
                addMenuItem(menu, "匯入清洗工作結果", enabled: meeting.prepared && !desk.busy, help: "從 AI 助理寫入的清洗工作結果匯入") { desk.importCleanJob() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
                addCleanProfileSubmenu(menu)
                addMenuItem(menu, "新增／編輯", enabled: !desk.busy) { desk.editNotesFormat() }
                addMenuItem(menu, "刪除自訂", enabled: selectedNotesFormatIsCustom && !desk.busy) { desk.deleteNotesFormat() }
            case .hasNotes:
                addMenuItem(menu, "清洗", enabled: meeting.prepared && !desk.profile.isEmpty && !desk.busy) { beginReclean() }
                addMenuItem(menu, "匯入清洗工作結果", enabled: meeting.prepared && !desk.busy, help: "從 AI 助理寫入的清洗工作結果匯入") { desk.importCleanJob() }
                addMenuItem(menu, "從本機 TXT 匯入", enabled: meeting.prepared && !desk.busy, help: "選擇本機已整理好的清洗稿 TXT") { desk.importCleanedFile() }
                addCleanProfileSubmenu(menu)
                addNotesFormatSubmenu(menu)
                addNotesProfileSubmenu(menu)
                addMenuItem(menu, "新增／編輯", enabled: !desk.busy) { desk.editNotesFormat() }
                addMenuItem(menu, "刪除自訂", enabled: selectedNotesFormatIsCustom && !desk.busy) { desk.deleteNotesFormat() }
                addMenuItem(menu, "匯入會議記錄", enabled: !desk.busy) { desk.importNotes() }
            case .organize:
                break
            }
        }
        menu.addItem(.separator())
        addMenuItem(menu, "刪除會議", enabled: !desk.busy, destructive: true) { showDelete = true }
        return menu
    }
    func beginReclean() {
        // 從「⋯」進入重新清洗只換操作列；按「清洗」才建立工作，取消則回到原階段（PR #60）。
        recleaning = true
    }
    func addMenuItem(_ menu: NSMenu, _ title: String, enabled: Bool, help: String = "", destructive: Bool = false, action: @escaping () -> Void) {
        let target = MenuActionTarget(action)
        overflowMenuStore.targets.append(target)
        let item = NSMenuItem(title: title, action: #selector(MenuActionTarget.invoke(_:)), keyEquivalent: "")
        item.target = target
        item.isEnabled = enabled
        item.toolTip = help.isEmpty ? nil : help
        if destructive && enabled {
            // macOS 14 選單用 attributedTitle 顯示紅色，同時保留原本的「刪除會議」名稱（PR #59）。
            // 停用時不要套 attributedTitle，否則深色模式仍會看到淡紅（PR #60）。
            item.attributedTitle = NSAttributedString(string: title, attributes: [
                .foregroundColor: NSColor.systemRed,
                .font: NSFont.menuFont(ofSize: 0),
            ])
        }
        menu.addItem(item)
    }
    func addSubmenuItem(_ menu: NSMenu, _ title: String, selected: Bool, enabled: Bool, action: @escaping () -> Void) {
        let target = MenuActionTarget(action)
        overflowMenuStore.targets.append(target)
        let item = NSMenuItem(title: title, action: #selector(MenuActionTarget.invoke(_:)), keyEquivalent: "")
        item.target = target
        item.isEnabled = enabled
        item.state = selected ? .on : .off
        menu.addItem(item)
    }
    func addCleanProfileSubmenu(_ menu: NSMenu) {
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        addSubmenuItem(submenu, desk.profiles.isEmpty ? "尚未設定提示詞" : "選擇提示詞", selected: desk.profile.isEmpty, enabled: !desk.busy) {
            desk.profile = ""
        }
        for profile in desk.profiles {
            let key = profile["key"] as? String ?? ""
            addSubmenuItem(submenu, profile["label"] as? String ?? "", selected: desk.profile == key, enabled: !desk.busy) {
                desk.profile = key
            }
        }
        let item = NSMenuItem(title: "清洗選項", action: nil, keyEquivalent: "")
        item.submenu = submenu
        item.isEnabled = !desk.busy
        menu.addItem(item)
    }
    func addNotesFormatSubmenu(_ menu: NSMenu) {
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        for format in desk.notesFormats {
            let key = format["key"] as? String ?? ""
            addSubmenuItem(submenu, format["label"] as? String ?? "", selected: desk.notesFormat == key, enabled: !desk.busy) {
                desk.notesFormat = key
            }
        }
        let item = NSMenuItem(title: "會議記錄格式", action: nil, keyEquivalent: "")
        item.submenu = submenu
        item.isEnabled = !desk.busy
        menu.addItem(item)
    }
    func addNotesProfileSubmenu(_ menu: NSMenu) {
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        addSubmenuItem(submenu, "不使用", selected: desk.notesProfile.isEmpty, enabled: !desk.busy) {
            desk.notesProfile = ""
        }
        for profile in desk.profiles where (profile["key"] as? String) != "builtin-proofread" && (profile["available"] as? Bool) == true {
            let key = profile["key"] as? String ?? ""
            addSubmenuItem(submenu, profile["label"] as? String ?? "", selected: desk.notesProfile == key, enabled: !desk.busy) {
                desk.notesProfile = key
            }
        }
        let item = NSMenuItem(title: "背景提示詞（選用）", action: nil, keyEquivalent: "")
        item.submenu = submenu
        item.isEnabled = !desk.busy
        menu.addItem(item)
    }
    @ViewBuilder func meetingStageActions(_ meeting: Meeting) -> some View {
        switch meetingActionStage(meeting) {
        case .organize:
            EmptyView()
        case .pendingTranscription:
            Button("轉錄並整理") { desk.run() }
                .buttonStyle(DeskPrimaryButtonStyle())
                .disabled(desk.busy)
        case .pendingPrepare:
            Button("整理逐字稿") { desk.run() }
                .buttonStyle(DeskPrimaryButtonStyle())
                .disabled(desk.busy)
        case .pendingClean:
            HStack(spacing: 8) {
                cleanProfilePicker()
                if agentConnected {
                    Button("清洗") { desk.handoff() }
                        .disabled(!meeting.prepared || desk.profile.isEmpty || desk.busy)
                        .buttonStyle(DeskPrimaryButtonStyle())
                } else {
                    // 未接上 AI 助理時改突出「接上 AI 助理」，「清洗」仍可按，不新增必須先接上的限制（PR #60）。
                    Button("清洗") { desk.handoff() }
                        .disabled(!meeting.prepared || desk.profile.isEmpty || desk.busy)
                        .buttonStyle(DeskSecondaryButtonStyle())
                }
            }
        case .waitingCleanImport:
            Button("匯入清洗工作結果", action: desk.importCleanJob)
                .disabled(!meeting.prepared || desk.busy)
                .buttonStyle(DeskPrimaryButtonStyle())
                .help("從 AI 助理寫入的清洗工作結果匯入")
        case .pendingReview:
            Button("已檢查，確認清洗稿") { desk.showReview = true }
                .buttonStyle(DeskPrimaryButtonStyle())
                .disabled(desk.busy)
        case .pendingNotes:
            // 「內容已由你確認」只留進度旁那一個，這裡不再重複（PR #60）。
            HStack(spacing: 8) {
                Button("準備會議記錄交接") { desk.handoff(summary: true) }
                    .buttonStyle(DeskPrimaryButtonStyle())
                Button("匯入會議記錄") { desk.importNotes() }
                    .buttonStyle(DeskSecondaryButtonStyle())
            }
            .disabled(desk.busy)
        case .hasNotes:
            // 已有會議記錄後「準備會議記錄交接」改為一般按鈕，不可再高亮（PR #59）。
            HStack(spacing: 8) {
                Button("準備會議記錄交接") { desk.handoff(summary: true) }
                    .buttonStyle(DeskSecondaryButtonStyle())
            }
            .disabled(desk.busy)
        }
    }
    func step(_ number: String, _ label: String, _ complete: Bool) -> some View {
        HStack(spacing: 8) {
            Text(complete ? "✓" : number).font(.system(size: 11, weight: .semibold))
                .frame(width: 27, height: 27).background(complete ? DeskTheme.progressDone.opacity(0.16) : Color.secondary.opacity(0.08)).clipShape(Circle())
            Text(label).font(.system(size: 11, weight: .medium))
            Spacer(minLength: 4)
        }.foregroundStyle(complete ? DeskTheme.progressDone : .secondary)
    }
}

private struct DeskFailureDialog: View {
    @ObservedObject var desk: Desk
    var body: some View {
        DeskDialog(title: "操作未完成", subtitle: desk.error ?? "", width: 360) {
            // 空白 middle 在 sheet 給無限高時會被撐開，改放固定高度的內容。
            Color.clear.frame(height: 0)
        } footer: {
            HStack(spacing: 10) {
                if !desk.errorDetails.isEmpty {
                    Button("詳細資訊…") { desk.showErrorDetails = true }
                        .buttonStyle(DeskSecondaryButtonStyle(fillsWidth: true))
                }
                Button("知道了") { desk.dismissFailure() }
                    .buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true))
                    .keyboardShortcut(.defaultAction)
            }
        }
        .accessibilityAddTraits(.isModal)
    }
}

private struct DeskFailureDetailsDialog: View {
    @ObservedObject var desk: Desk
    var body: some View {
        DeskDialog(title: "錯誤詳細資訊", width: 480, height: 360) {
            ScrollView {
                Text(desk.errorDetails)
                    .textSelection(.enabled)
                    .foregroundStyle(DeskTheme.text)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        } footer: {
            HStack {
                Spacer()
                Button("關閉") { desk.showErrorDetails = false }
                    .buttonStyle(DeskPrimaryButtonStyle())
                    .keyboardShortcut(.defaultAction)
            }
        }
        .accessibilityAddTraits(.isModal)
    }
}

private final class DeskFailureSheetWindow: NSWindow {
    var onReturn: (() -> Void)?
    var onEscape: (() -> Void)?
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    override func cancelOperation(_ sender: Any?) { onEscape?() }
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.keyCode == 53 {
            onEscape?()
            return true
        }
        if event.keyCode == 36 || event.keyCode == 76 {
            onReturn?()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

private struct DeskFailureHost: NSViewRepresentable {
    @ObservedObject var desk: Desk
    func makeCoordinator() -> Coordinator { Coordinator() }
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        context.coordinator.hostView = view
        return view
    }
    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.hostView = nsView
        context.coordinator.schedule(desk: desk)
    }
    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        coordinator.teardown()
    }

    final class Coordinator: NSObject {
        enum Presented { case none, error, details }
        weak var hostView: NSView?
        private weak var desk: Desk?
        private var presented: Presented = .none
        private var sheetWindow: DeskFailureSheetWindow?
        private var hosting: NSHostingView<AnyView>?
        private weak var parentWindow: NSWindow?
        private var scheduled = false
        private var closing = false

        func schedule(desk: Desk) {
            self.desk = desk
            guard !scheduled else { return }
            scheduled = true
            DispatchQueue.main.async { [weak self] in
                self?.scheduled = false
                self?.apply()
            }
        }

        func teardown() {
            NotificationCenter.default.removeObserver(self)
            if let sheetWindow, let parent = sheetWindow.sheetParent {
                parent.endSheet(sheetWindow)
            }
            sheetWindow = nil
            hosting = nil
            presented = .none
        }

        private func desiredState() -> Presented {
            guard let desk else { return .none }
            if desk.showErrorDetails && !desk.errorDetails.isEmpty { return .details }
            if desk.error != nil { return .error }
            return .none
        }

        private func apply() {
            if closing { return }
            let desired = desiredState()
            if desired == .none {
                if presented != .none || sheetWindow?.sheetParent != nil {
                    endPresented()
                }
                return
            }
            if let sheetWindow, sheetWindow.sheetParent != nil {
                if presented != desired { updateContent(desired) }
                return
            }
            present(desired)
        }

        private func present(_ state: Presented) {
            guard let desk, let main = hostView?.window ?? NSApp.mainWindow else {
                DispatchQueue.main.async { [weak self] in self?.apply() }
                return
            }
            let parent = topmostWindow(from: main)
            if parent is DeskFailureSheetWindow {
                DispatchQueue.main.async { [weak self] in self?.apply() }
                return
            }
            let window = sheetWindow ?? makeSheetWindow(desk: desk)
            sheetWindow = window
            updateContent(state)
            parentWindow = parent
            presented = state
            NotificationCenter.default.removeObserver(self, name: NSWindow.willCloseNotification, object: nil)
            NotificationCenter.default.addObserver(self, selector: #selector(windowWillClose(_:)), name: NSWindow.willCloseNotification, object: nil)
            parent.beginSheet(window) { [weak self] _ in
                guard let self else { return }
                self.closing = false
                if self.sheetWindow === window {
                    self.presented = .none
                    if self.desiredState() == .none {
                        self.sheetWindow = nil
                        self.hosting = nil
                    }
                }
                DispatchQueue.main.async { self.apply() }
            }
        }

        private func updateContent(_ state: Presented) {
            guard let desk, let sheetWindow else { return }
            let root: AnyView = state == .details
                ? AnyView(DeskFailureDetailsDialog(desk: desk))
                : AnyView(DeskFailureDialog(desk: desk))
            let hosting = self.hosting ?? NSHostingView(rootView: root)
            hosting.rootView = root
            hosting.layoutSubtreeIfNeeded()
            var size = hosting.fittingSize
            if size.width < 1 { size = NSSize(width: state == .details ? 480 : 360, height: state == .details ? 360 : 150) }
            sheetWindow.contentView = hosting
            sheetWindow.setContentSize(size)
            self.hosting = hosting
            presented = state
        }

        private func makeSheetWindow(desk: Desk) -> DeskFailureSheetWindow {
            let window = DeskFailureSheetWindow(
                contentRect: NSRect(x: 0, y: 0, width: 360, height: 150),
                styleMask: [.titled, .fullSizeContentView],
                backing: .buffered,
                defer: false
            )
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.isReleasedWhenClosed = false
            window.onEscape = { [weak desk] in
                if desk?.showErrorDetails == true { desk?.showErrorDetails = false }
                else { desk?.dismissFailure() }
            }
            window.onReturn = { [weak desk] in
                if desk?.showErrorDetails == true { desk?.showErrorDetails = false }
                else { desk?.dismissFailure() }
            }
            return window
        }

        private func endPresented() {
            guard let sheetWindow, let parent = sheetWindow.sheetParent ?? parentWindow else {
                presented = .none
                self.sheetWindow = nil
                hosting = nil
                return
            }
            closing = true
            parent.endSheet(sheetWindow)
        }

        @objc private func windowWillClose(_ notification: Notification) {
            guard !closing, desiredState() != .none else { return }
            guard let closingWindow = notification.object as? NSWindow else { return }
            if closingWindow === sheetWindow { return }
            if closingWindow === parentWindow || closingWindow === hostView?.window {
                DispatchQueue.main.async { [weak self] in
                    guard let self else { return }
                    self.presented = .none
                    self.apply()
                }
            }
        }

        private func topmostWindow(from window: NSWindow) -> NSWindow {
            var current = window
            var seen: Set<ObjectIdentifier> = [ObjectIdentifier(window)]
            while let sheet = current.attachedSheet, seen.insert(ObjectIdentifier(sheet)).inserted {
                if sheet is DeskFailureSheetWindow { break }
                current = sheet
            }
            return current
        }
    }
}

private struct MeetingNotesView: View {
    let markdown: String
    private let labelWidth: CGFloat = 108

    var body: some View {
        let document = parseMeetingNotesMarkdown(markdown)
        // 長會議記錄用 LazyVStack，避免一次排出全部段落（PR #62）。
        LazyVStack(alignment: .leading, spacing: 16) {
            HStack {
                Spacer()
                Button("複製全文") { copyMeetingNotes(markdown) }
                    .buttonStyle(DeskSecondaryButtonStyle())
            }
            if document.isEmpty {
                Text(markdown)
                    .font(.system(size: 14))
                    .foregroundStyle(DeskTheme.text)
                    .textSelection(.enabled)
            } else {
                notesBlocks(document.preamble, indented: false)
                if let title = document.title {
                    notesInline(title, size: 22, weight: .semibold)
                        .accessibilityAddTraits(.isHeader)
                }
                notesBlocks(document.intro, indented: true)
                ForEach(Array(document.sections.enumerated()), id: \.offset) { _, section in
                    notesSection(section)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .contextMenu {
            // 跨區塊選取不保證，所以提供複製原始 Markdown 全文（PR #62）。
            Button("複製全文") { copyMeetingNotes(markdown) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityAction(named: "複製全文") { copyMeetingNotes(markdown) }
    }

    private func notesSection(_ section: MeetingNotesSection) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Rectangle()
                .fill(DeskTheme.hairline)
                .frame(height: 1)
            HStack(alignment: .top, spacing: 16) {
                notesInline(section.heading, size: 13, weight: .semibold, color: DeskTheme.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(width: labelWidth, alignment: .leading)
                    .accessibilityAddTraits(.isHeader)
                notesBlocks(section.blocks, indented: false)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder
    private func notesBlocks(_ blocks: [MeetingNotesBlock], indented: Bool) -> some View {
        if !blocks.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                    notesBlock(block)
                }
            }
            .padding(.leading, indented ? labelWidth + 16 : 0)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private func notesBlock(_ block: MeetingNotesBlock) -> some View {
        switch block {
        case .paragraph(let text):
            notesInline(text)
        case .subheading(_, let text):
            // notesInline 內層已設字型，粗體要從參數傳進去才看得到（PR #62）。
            notesInline(text, size: 14, weight: .semibold)
                .accessibilityAddTraits(.isHeader)
        case .list(let items):
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    notesListItem(item)
                }
            }
        case .code(let text):
            Text(text)
                .font(.system(size: 13, design: .monospaced))
                .foregroundStyle(DeskTheme.text)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        case .quote(let text):
            // 引用直線跟著文字高度，避免無限拉高後把前面的表格或段落擠成「…」（PR #62）。
            notesInline(text)
                .padding(.leading, 10)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(DeskTheme.hairline)
                        .frame(width: 2)
                }
        case .table(let text), .raw(let text):
            Text(text)
                .font(.system(size: 14))
                .foregroundStyle(DeskTheme.text)
                .lineSpacing(6)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        case .thematicBreak:
            Rectangle()
                .fill(DeskTheme.hairline)
                .frame(height: 1)
                .padding(.vertical, 4)
        }
    }

    private func notesListItem(_ item: MeetingNotesListItem) -> some View {
        HStack(alignment: .top, spacing: 8) {
            if let checked = item.todoChecked {
                Image(systemName: checked ? "checkmark.square" : "square")
                    .font(.system(size: 13))
                    .foregroundStyle(DeskTheme.secondaryText)
                    .accessibilityLabel(checked ? "已完成" : "未完成")
                    .frame(width: 16, alignment: .leading)
            } else if item.ordered, let number = item.number {
                Text("\(number).")
                    .font(.system(size: 14))
                    .foregroundStyle(DeskTheme.text)
                    .frame(minWidth: 22, alignment: .trailing)
            } else if item.level > 0 {
                // 第一層清單不顯示項目符號；只有巢狀層才顯示（PR #62）。
                Text("•")
                    .font(.system(size: 14))
                    .foregroundStyle(DeskTheme.text)
                    .frame(width: 12, alignment: .leading)
            }
            notesInline(item.text)
        }
        .padding(.leading, CGFloat(item.level) * 16)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private func notesInline(
        _ text: String,
        size: CGFloat = 14,
        weight: Font.Weight = .regular,
        color: Color = DeskTheme.text
    ) -> some View {
        Text(meetingNotesAttributedInline(text))
            .font(.system(size: size, weight: weight))
            .foregroundStyle(color)
            .lineSpacing(6)
            .textSelection(.enabled)
            .tint(DeskTheme.primaryFill)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private func copyMeetingNotes(_ markdown: String) {
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(markdown, forType: .string)
}

private struct AppearanceSwitcher: View {
    @ObservedObject var desk: Desk
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        HStack(spacing: 2) {
            ForEach(DeskAppearancePreference.allCases, id: \.self) { option in
                Button {
                    desk.setAppearancePreference(option, originInWindow: NSApp.currentEvent?.locationInWindow)
                } label: {
                    HStack(spacing: 4) {
                        if let symbol = option.symbol {
                            Image(systemName: symbol)
                                .font(.system(size: 10, weight: .semibold))
                        }
                        Text(option.title)
                    }
                    .font(.system(size: 11, weight: desk.appearancePreference == option ? .semibold : .medium))
                    .foregroundStyle(desk.appearancePreference == option ? DeskTheme.text : DeskTheme.secondaryText)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .background(desk.appearancePreference == option ? selectedFill : Color.clear)
                    .clipShape(Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(option.title)
                .accessibilityValue(desk.appearancePreference == option ? "已選取" : "未選取")
                .accessibilityAddTraits(desk.appearancePreference == option ? .isSelected : [])
            }
        }
        .padding(3)
        .background(trackFill)
        .clipShape(Capsule())
        .overlay(Capsule().strokeBorder(DeskTheme.hairline, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("外觀")
        // Tab 聚焦此群組後，左右鍵可切換三個選項（PR #63）。
        .focusable()
        .onMoveCommand(perform: moveSelection)
        .onKeyPress(.leftArrow) {
            moveSelection(.left)
            return .handled
        }
        .onKeyPress(.rightArrow) {
            moveSelection(.right)
            return .handled
        }
    }

    // 日間軌道用淺灰藍、選取塊用白色，才看得出選了哪一個；夜間維持原本對比（PR #63）。
    private var trackFill: Color {
        colorScheme == .dark ? DeskTheme.searchFill : DeskTheme.sidebarTop
    }

    private var selectedFill: Color {
        colorScheme == .dark ? DeskTheme.selectedMeeting : DeskTheme.card
    }

    private func moveSelection(_ direction: MoveCommandDirection) {
        let options = DeskAppearancePreference.allCases
        guard let index = options.firstIndex(of: desk.appearancePreference) else { return }
        switch direction {
        case .left:
            desk.setAppearancePreference(options[max(index - 1, 0)])
        case .right:
            desk.setAppearancePreference(options[min(index + 1, options.count - 1)])
        default:
            break
        }
    }
}

private struct DeskPrimaryButtonStyle: ButtonStyle {
    var large = false
    // 側欄「接上 AI 助理」要佔滿整列；fixedSize 會讓外層 maxWidth 失效（PR #60）。
    var fillsWidth = false
    @Environment(\.isEnabled) private var isEnabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: large ? 14 : 12, weight: .semibold))
            .foregroundStyle(DeskTheme.primaryText)
            .padding(.horizontal, large ? 16 : 12)
            .padding(.vertical, large ? 8 : 6)
            .frame(maxWidth: fillsWidth ? .infinity : nil)
            .background(DeskTheme.primaryFill)
            .clipShape(Capsule())
            .fixedSize(horizontal: !fillsWidth, vertical: false)
            .opacity(isEnabled ? (configuration.isPressed ? 0.82 : 1) : 0.45)
    }
}

private struct DeskSecondaryButtonStyle: ButtonStyle {
    // 設定、改名與格式的底部取消要跟儲存等寬填滿整列（PR #61）。
    var fillsWidth = false
    @Environment(\.isEnabled) private var isEnabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(DeskTheme.text)
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .frame(maxWidth: fillsWidth ? .infinity : nil)
            .background(DeskTheme.secondaryFill)
            .clipShape(Capsule())
            .fixedSize(horizontal: !fillsWidth, vertical: false)
            .opacity(isEnabled ? (configuration.isPressed ? 0.82 : 1) : 0.45)
    }
}

/// 設定、編輯、改名、格式、匯入與錯誤詳細資訊共用的彈窗外觀（PR #61）。
/// 底部按鈕固定在 footer，內容過長時只捲中段；高度上限避免最小視窗把彈窗裁掉。
private struct DeskDialog<Middle: View, Footer: View>: View {
    let title: String
    var subtitle: String = ""
    var width: CGFloat = 520
    var height: CGFloat? = nil
    @ViewBuilder var middle: () -> Middle
    @ViewBuilder var footer: () -> Footer

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                Text(title)
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(DeskTheme.text)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 13))
                        .foregroundStyle(DeskTheme.secondaryText)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(.horizontal, 22)
            .padding(.top, 20)
            .padding(.bottom, 12)

            middle()
                .frame(maxWidth: .infinity, maxHeight: height == nil ? nil : .infinity, alignment: .topLeading)
                .padding(.horizontal, 22)

            footer()
                .padding(.horizontal, 22)
                .padding(.top, 14)
                .padding(.bottom, 18)
        }
        .frame(width: width)
        .frame(height: height)
        .frame(maxHeight: 600)
        .background(DeskTheme.dialogFill)
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        .background(DeskSheetChrome())
        .presentationBackground(DeskTheme.dialogFill)
        .presentationCornerRadius(20)
    }
}

/// macOS sheet 不一定吃 presentationCornerRadius，改由實際視窗套 20pt 圓角（PR #61）。
private struct DeskSheetChrome: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async { apply(view.window) }
        return view
    }
    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async { apply(nsView.window) }
    }
    private func apply(_ window: NSWindow?) {
        guard let window else { return }
        window.isOpaque = false
        window.backgroundColor = .clear
        window.contentView?.wantsLayer = true
        window.contentView?.layer?.cornerRadius = 20
        window.contentView?.layer?.masksToBounds = true
        window.contentView?.layer?.cornerCurve = .continuous
        if let frameView = window.contentView?.superview {
            frameView.wantsLayer = true
            frameView.layer?.cornerRadius = 20
            frameView.layer?.masksToBounds = true
            frameView.layer?.cornerCurve = .continuous
        }
    }
}

/// 輸入框用白底加細邊框；選到時改藍框，鍵盤操作才看得到目前欄位（PR #61）。
private struct DeskFieldChrome: ViewModifier {
    var focused = false
    func body(content: Content) -> some View {
        content
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(DeskTheme.fieldFill)
            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(focused ? DeskTheme.dropBorder : DeskTheme.hairline, lineWidth: focused ? 2 : 1)
            )
    }
}

private struct DeskGroupCard<Content: View>: View {
    @ViewBuilder var content: () -> Content
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            content()
        }
        .background(DeskTheme.fieldFill)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(DeskTheme.hairline, lineWidth: 1)
        )
    }
}

private struct PendingTranscriptionPlaceholder: View {
    var body: some View {
        VStack(spacing: 14) {
            Spacer()
            Image(systemName: "waveform")
                .font(.system(size: 28, weight: .light))
                .foregroundStyle(DeskTheme.progressDone)
            Text("轉錄完成後，逐字稿會出現在這裡。")
                .font(.system(size: 13))
                .foregroundStyle(DeskTheme.secondaryText)
            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private enum DeskGlassMetrics {
    static let width: CGFloat = 56
    static let height: CGFloat = 74
    static let streamAbove: CGFloat = 26
    static let wallInset: CGFloat = 2
    static let fullTopGap: CGFloat = 5
    static let bottomRadius: CGFloat = 5
    static let topTaper: CGFloat = 1.5
    static let bottomTaper: CGFloat = 7
    static let waterWave: CGFloat = 1.6

    static func waterSurfaceDrop(waterHeight: CGFloat) -> CGFloat {
        guard waterHeight > 0 else { return 0 }
        return min(waterWave, max(waterHeight * 0.08, 0))
    }
}

private struct DeskGlassShape: Shape {
    var closed = true
    var inset: CGFloat = 0

    func path(in rect: CGRect) -> Path {
        let box = rect.insetBy(dx: inset, dy: inset)
        let topInset = DeskGlassMetrics.topTaper
        let bottomInset = DeskGlassMetrics.bottomTaper
        let radius = min(DeskGlassMetrics.bottomRadius, box.height * 0.12)
        var path = Path()
        path.move(to: CGPoint(x: box.minX + topInset, y: box.minY))
        path.addLine(to: CGPoint(x: box.minX + bottomInset, y: box.maxY - radius))
        path.addQuadCurve(
            to: CGPoint(x: box.minX + bottomInset + radius, y: box.maxY),
            control: CGPoint(x: box.minX + bottomInset, y: box.maxY)
        )
        path.addLine(to: CGPoint(x: box.maxX - bottomInset - radius, y: box.maxY))
        path.addQuadCurve(
            to: CGPoint(x: box.maxX - bottomInset, y: box.maxY - radius),
            control: CGPoint(x: box.maxX - bottomInset, y: box.maxY)
        )
        path.addLine(to: CGPoint(x: box.maxX - topInset, y: box.minY))
        if closed {
            path.closeSubpath()
        }
        return path
    }
}

private struct DeskWaterSurface: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.midY))
        path.addQuadCurve(
            to: CGPoint(x: rect.midX, y: rect.midY),
            control: CGPoint(x: rect.minX + rect.width * 0.25, y: rect.minY)
        )
        path.addQuadCurve(
            to: CGPoint(x: rect.maxX, y: rect.midY),
            control: CGPoint(x: rect.minX + rect.width * 0.75, y: rect.maxY)
        )
        return path
    }
}

private struct DeskWaterBody: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        let wave = DeskGlassMetrics.waterSurfaceDrop(waterHeight: rect.height)
        path.move(to: CGPoint(x: rect.minX, y: rect.minY + wave))
        path.addQuadCurve(
            to: CGPoint(x: rect.midX, y: rect.minY + wave),
            control: CGPoint(x: rect.minX + rect.width * 0.25, y: rect.minY)
        )
        path.addQuadCurve(
            to: CGPoint(x: rect.maxX, y: rect.minY + wave),
            control: CGPoint(x: rect.minX + rect.width * 0.75, y: rect.minY + wave * 2)
        )
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        path.closeSubpath()
        return path
    }
}

/// 水流用 Core Animation 畫在小圖層上，避免每秒重繪整個主畫面。
private struct DeskPourStreamView: NSViewRepresentable {
    var active: Bool
    var color: NSColor

    func makeNSView(context: Context) -> StreamNSView {
        StreamNSView()
    }

    func updateNSView(_ nsView: StreamNSView, context: Context) {
        nsView.update(active: active, color: color)
    }

    final class StreamNSView: NSView {
        private let stream = CALayer()
        private var animating = false

        override init(frame frameRect: NSRect) {
            super.init(frame: frameRect)
            wantsLayer = true
            stream.cornerRadius = 1
            layer?.addSublayer(stream)
        }

        required init?(coder: NSCoder) { nil }

        override func layout() {
            super.layout()
            stream.frame = CGRect(x: bounds.midX - 1, y: 0, width: 2, height: bounds.height)
        }

        func update(active: Bool, color: NSColor) {
            stream.backgroundColor = color.cgColor
            if active {
                guard !animating else { return }
                let pulse = CABasicAnimation(keyPath: "opacity")
                pulse.fromValue = 0.28
                pulse.toValue = 0.92
                pulse.duration = 0.48
                pulse.autoreverses = true
                pulse.repeatCount = .infinity
                pulse.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
                stream.add(pulse, forKey: "pour")
                animating = true
            } else {
                stream.removeAnimation(forKey: "pour")
                stream.opacity = 0
                animating = false
            }
        }
    }
}

private struct DeskAnimationVisibility: NSViewRepresentable {
    var onChange: (Bool) -> Void

    func makeNSView(context: Context) -> VisibilityNSView {
        let view = VisibilityNSView()
        view.onChange = onChange
        return view
    }

    func updateNSView(_ nsView: VisibilityNSView, context: Context) {
        nsView.onChange = onChange
        // 畫面更新中不可同步改 @State，改到下一個 run loop 再回報。
        DispatchQueue.main.async { nsView.reportIfChanged() }
    }

    final class VisibilityNSView: NSView {
        var onChange: ((Bool) -> Void)?
        private var observers: [NSObjectProtocol] = []
        private var lastVisible: Bool?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            observers.forEach { NotificationCenter.default.removeObserver($0) }
            observers.removeAll()
            let center = NotificationCenter.default
            let names: [Notification.Name] = [
                NSApplication.didHideNotification,
                NSApplication.didUnhideNotification,
                NSWindow.didMiniaturizeNotification,
                NSWindow.didDeminiaturizeNotification,
                NSWindow.didChangeOcclusionStateNotification,
            ]
            for name in names {
                observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                    self?.reportIfChanged()
                })
            }
            reportIfChanged()
        }

        deinit {
            observers.forEach { NotificationCenter.default.removeObserver($0) }
        }

        func reportIfChanged() {
            let visible: Bool
            if let window {
                visible = !NSApp.isHidden
                    && window.isVisible
                    && !window.isMiniaturized
                    && window.occlusionState.contains(.visible)
            } else {
                visible = false
            }
            guard lastVisible != visible else { return }
            lastVisible = visible
            DispatchQueue.main.async { [weak self] in
                self?.onChange?(visible)
            }
        }
    }
}

private struct TranscriptionProgressPane: View {
    let state: TranscriptionProgressState
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var windowVisible = true
    @State private var fill: Double = 0
    @State private var shownPercent: Int? = nil

    private var animationsPaused: Bool { reduceMotion || !windowVisible }
    private var showStream: Bool {
        !animationsPaused && shownPercent != nil && (shownPercent ?? 0) < 100
    }

    var body: some View {
        VStack(spacing: 8) {
            Spacer()
            glassStack
            if let percent = shownPercent {
                HStack(alignment: .firstTextBaseline, spacing: 1) {
                    Text("\(percent)")
                        .font(.system(size: 26, weight: .medium))
                        .foregroundStyle(DeskTheme.text)
                        .contentTransition(animationsPaused ? .identity : .numericText())
                    Text("%")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(DeskTheme.secondaryText)
                }
            }
            Text(transcriptionGlassCaption(state))
                .font(.system(size: 12))
                .foregroundStyle(DeskTheme.secondaryText)
                .multilineTextAlignment(.center)
            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(
            DeskAnimationVisibility { visible in
                windowVisible = visible
            }
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("轉錄進度")
        .accessibilityValue(transcriptionAccessibilityValue(state))
        .onAppear { syncProgress(animated: false) }
        .onChange(of: state.waterFill) { syncProgress(animated: !animationsPaused) }
        .onChange(of: state.displayedPercent) { syncProgress(animated: !animationsPaused) }
        .onChange(of: animationsPaused) { syncProgress(animated: false) }
    }

    private var glassStack: some View {
        let innerHeight = DeskGlassMetrics.height - DeskGlassMetrics.fullTopGap - DeskGlassMetrics.wallInset
        let waterHeight = innerHeight * fill
        // 水面中央因起伏下移，水流要接到那裡；0% 仍止於杯底內側。
        let streamHeight = DeskGlassMetrics.streamAbove + DeskGlassMetrics.fullTopGap + innerHeight - waterHeight
            + DeskGlassMetrics.waterSurfaceDrop(waterHeight: waterHeight)
        return ZStack(alignment: .top) {
            VStack(spacing: 0) {
                Color.clear.frame(height: DeskGlassMetrics.streamAbove)
                glass
                    .frame(width: DeskGlassMetrics.width, height: DeskGlassMetrics.height)
                Ellipse()
                    .fill(DeskTheme.glassShadow)
                    .frame(width: 36, height: 6)
                    .padding(.top, 3)
            }
            if showStream {
                // 水流畫在水面之後，高度停在目前水面，0% 時接到杯底。
                DeskPourStreamView(
                    active: true,
                    color: NSColor(DeskTheme.glassStream)
                )
                .frame(width: 3, height: max(streamHeight, 8))
            }
        }
        .frame(width: DeskGlassMetrics.width, height: DeskGlassMetrics.streamAbove + DeskGlassMetrics.height + 12)
    }

    private var glass: some View {
        ZStack {
            DeskGlassShape()
                .fill(DeskTheme.glassBody)
            GeometryReader { proxy in
                let innerTop = DeskGlassMetrics.fullTopGap
                let innerBottom = DeskGlassMetrics.wallInset
                let innerHeight = max(0, proxy.size.height - innerTop - innerBottom)
                let waterHeight = innerHeight * fill
                ZStack(alignment: .top) {
                    LinearGradient(
                        colors: [DeskTheme.glassWaterTop, DeskTheme.glassWaterBottom],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .clipShape(DeskWaterBody())
                    DeskWaterSurface()
                        .stroke(DeskTheme.glassWaterSurface.opacity(0.85), lineWidth: 1)
                        .frame(height: 3)
                        .opacity(fill > 0.02 && fill < 0.995 ? 1 : 0)
                }
                .frame(width: proxy.size.width - DeskGlassMetrics.wallInset * 2, height: waterHeight)
                .clipShape(DeskWaterBody())
                .padding(.horizontal, DeskGlassMetrics.wallInset)
                .padding(.bottom, innerBottom)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
            }
            .clipShape(DeskGlassShape(inset: DeskGlassMetrics.wallInset))
            Capsule()
                .fill(DeskTheme.glassHighlight)
                .frame(width: 1.5, height: 46)
                .offset(x: -18, y: 2)
            DeskGlassShape(closed: false)
                .stroke(DeskTheme.glassStroke, style: StrokeStyle(lineWidth: 1, lineCap: .round, lineJoin: .round))
        }
    }

    private func syncProgress(animated: Bool) {
        let nextFill = state.waterFill
        let nextPercent = state.displayedPercent
        if animated {
            withAnimation(.easeInOut(duration: 0.38)) {
                fill = nextFill
                shownPercent = nextPercent
            }
        } else {
            fill = nextFill
            shownPercent = nextPercent
        }
    }
}

private struct MeetingDeskWindowChrome: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async { configure(view.window) }
        return view
    }
    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async { configure(nsView.window) }
    }
    private func configure(_ window: NSWindow?) {
        guard let window else { return }
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.styleMask.insert(.fullSizeContentView)
        window.isMovableByWindowBackground = false
        window.title = "Meeting Desk"
        window.standardWindowButton(.closeButton)?.isHidden = false
        window.standardWindowButton(.miniaturizeButton)?.isHidden = false
        window.standardWindowButton(.zoomButton)?.isHidden = false
    }
}

private struct WindowDragHandle: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { DragView() }
    func updateNSView(_ nsView: NSView, context: Context) {}
    final class DragView: NSView {
        // 雙擊要能縮放；若在第一次 mouseDown 就 performDrag，第二次點擊會被吃掉（PR #60）。
        override func mouseDown(with event: NSEvent) {
            if event.clickCount == 2 {
                window?.performZoom(nil)
            }
        }
        override func mouseDragged(with event: NSEvent) {
            window?.performDrag(with: event)
        }
    }
}

enum DeskSidebar {
    static let defaultsKey = "MeetingDesk.sidebarCollapsed"
    static let expandedWidth: CGFloat = 242
    static let fadeDuration: Double = 0.2

    static func toggleLabel(collapsed: Bool) -> String {
        collapsed ? "展開側欄" : "收合側欄"
    }
}

private struct SidebarToggleButton: NSViewRepresentable {
    let collapsed: Bool
    let action: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(action: action) }

    func makeNSView(context: Context) -> NSButton {
        let image = NSImage(systemSymbolName: "sidebar.left", accessibilityDescription: DeskSidebar.toggleLabel(collapsed: collapsed)) ?? NSImage()
        let button = NSButton(image: image, target: context.coordinator, action: #selector(Coordinator.press(_:)))
        button.bezelStyle = .inline
        button.isBordered = false
        button.imagePosition = .imageOnly
        button.setButtonType(.momentaryChange)
        button.contentTintColor = NSColor(DeskTheme.secondaryText)
        button.setContentHuggingPriority(.required, for: .horizontal)
        button.setContentHuggingPriority(.required, for: .vertical)
        apply(button)
        return button
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: NSButton, context: Context) -> CGSize? {
        CGSize(width: 22, height: 22)
    }

    func updateNSView(_ button: NSButton, context: Context) {
        context.coordinator.action = action
        apply(button)
    }

    private func apply(_ button: NSButton) {
        let label = DeskSidebar.toggleLabel(collapsed: collapsed)
        button.setAccessibilityLabel(label)
        button.setAccessibilityTitle(label)
        button.toolTip = label
        button.isEnabled = true // 處理中也能收合或展開側欄。
    }

    final class Coordinator: NSObject {
        var action: () -> Void
        init(action: @escaping () -> Void) { self.action = action }
        @objc func press(_ sender: Any?) { action() }
    }
}

/// 逐字稿用原生文字元件顯示。SwiftUI 的 `Text` 遇到上千行可選取文字會卡住數秒；
/// 拆成逐行元件雖然快，但就不能跨行選取。
struct TranscriptText: NSViewRepresentable {
    let text: String
    let label: String

    func makeNSView(context: Context) -> TranscriptTextView { TranscriptTextView.make() }
    func updateNSView(_ view: TranscriptTextView, context: Context) {
        view.show(text)
        view.setAccessibilityLabel(label)
    }
    func sizeThatFits(_ proposal: ProposedViewSize, nsView: TranscriptTextView, context: Context) -> CGSize? {
        guard let width = proposal.width, width.isFinite, width > 0 else { return nil }
        return CGSize(width: width, height: nsView.height(forWidth: width))
    }
}

final class TranscriptTextView: NSTextView {
    static func make() -> TranscriptTextView {
        // 用 TextKit 1 取得準確的總高度，捲軸才不會跳動。
        let view = TranscriptTextView(usingTextLayoutManager: false)
        view.isEditable = false
        view.isSelectable = true
        view.isRichText = false
        view.drawsBackground = false
        view.textContainerInset = .zero
        view.textContainer?.lineFragmentPadding = 0
        view.textContainer?.widthTracksTextView = true
        view.isVerticallyResizable = false
        view.isHorizontallyResizable = false
        return view
    }

    /// 內容沒變就不重設，背景更新時才不會清掉使用者正在選取的文字。
    func show(_ text: String) {
        guard string != text else { return }
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = 7
        textStorage?.setAttributedString(NSAttributedString(string: text, attributes: [
            .font: NSFont.systemFont(ofSize: 14),
            .foregroundColor: NSColor(DeskTheme.text),
            .paragraphStyle: paragraph,
        ]))
        setSelectedRange(NSRange(location: 0, length: 0))
    }

    func height(forWidth width: CGFloat) -> CGFloat {
        guard let container = textContainer, let layout = layoutManager else { return 0 }
        if frame.width != width { setFrameSize(NSSize(width: width, height: frame.height)) }
        layout.ensureLayout(for: container)
        return ceil(layout.usedRect(for: container).height)
    }

    // 拖進來的音檔要交給整個視窗處理，不能被文字區攔住。
    override func updateDragTypeRegistration() { unregisterDraggedTypes() }
}

private struct PreviewTabFade: ViewModifier {
    let kind: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var opacity = 1.0

    func body(content: Content) -> some View {
        content
            .opacity(opacity)
            .onChange(of: kind) { _, _ in
                // 只在換預覽分頁時淡入，打字或進度更新不可重跑長文件。
                guard !reduceMotion else {
                    opacity = 1
                    return
                }
                opacity = 0
                withAnimation(.easeIn(duration: DeskSidebar.fadeDuration)) {
                    opacity = 1
                }
            }
    }
}

private struct WindowChromeMetrics: NSViewRepresentable {
    @Binding var trafficLightInset: CGFloat
    @Binding var isFullScreen: Bool
    var collapsed: Bool

    func makeNSView(context: Context) -> MetricsView {
        let view = MetricsView()
        view.onChange = { inset, full in
            DispatchQueue.main.async {
                trafficLightInset = inset
                isFullScreen = full
            }
        }
        return view
    }

    func updateNSView(_ nsView: MetricsView, context: Context) {
        nsView.collapsed = collapsed
        nsView.report()
    }

    final class MetricsView: NSView {
        var collapsed = false
        var onChange: ((CGFloat, Bool) -> Void)?
        private var observers: [NSObjectProtocol] = []

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            observers.forEach { NotificationCenter.default.removeObserver($0) }
            observers.removeAll()
            guard let window else {
                report()
                return
            }
            let names: [Notification.Name] = [
                NSWindow.didEnterFullScreenNotification,
                NSWindow.didExitFullScreenNotification,
                NSWindow.didResizeNotification,
            ]
            for name in names {
                observers.append(NotificationCenter.default.addObserver(forName: name, object: window, queue: .main) { [weak self] _ in
                    self?.report()
                })
            }
            report()
        }

        deinit {
            observers.forEach { NotificationCenter.default.removeObserver($0) }
        }

        func report() {
            guard let window else {
                onChange?(0, false)
                return
            }
            let full = window.styleMask.contains(.fullScreen)
            // 全螢幕時系統會藏紅黃綠燈，頂列不必再往右讓。
            if full || !collapsed {
                onChange?(0, full)
                return
            }
            var maxX: CGFloat = 0
            for type in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
                guard let button = window.standardWindowButton(type), !button.isHidden, button.alphaValue > 0.01 else { continue }
                let frame = button.convert(button.bounds, to: nil)
                maxX = max(maxX, frame.maxX)
            }
            if maxX < 1 { maxX = 70 }
            // 卡片左邊 10、頂列內距 22，按鈕要落在紅黃綠燈右側。
            onChange?(max(0, maxX + 8 - 32), full)
        }
    }
}

struct TranscriptEditor: View {
    @ObservedObject var desk: Desk
    let draft: EditDraft
    @State private var text: String
    @State private var cues: [SubtitleCue]
    @State private var error = ""
    @State private var confirmDiscard = false
    @FocusState private var textFocused: Bool
    @FocusState private var focusedCue: Int?
    init(desk: Desk, draft: EditDraft) {
        self.desk = desk
        self.draft = draft
        _text = State(initialValue: draft.text)
        _cues = State(initialValue: draft.cues)
    }
    var dirty: Bool { text != draft.text || cues.map(\.text) != draft.cues.map(\.text) }
    var body: some View {
        DeskDialog(title: draft.kind == "srt" ? "訂正字幕文字" : draft.kind == "cleaned" ? "編輯清洗稿" : "人工訂正逐字稿",
                   subtitle: draft.title, width: 720, height: 560) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Spacer()
                    if dirty { Text("尚未儲存").font(.caption).foregroundStyle(.orange) }
                }
                if draft.kind == "srt" {
                    Label("時間、序號與段落順序已鎖定", systemImage: "lock.fill")
                        .font(.callout)
                        .foregroundStyle(DeskTheme.text)
                    Text("字幕訂正獨立保存，會放入 LLM 交接包；不會自動改寫 TXT 逐字稿。")
                        .font(.caption)
                        .foregroundStyle(DeskTheme.secondaryText)
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 8) {
                            ForEach($cues) { $cue in
                                // 設計稿是左邊序號與時間、右邊輸入框，一段一列（PR #61）。
                                HStack(alignment: .center, spacing: 12) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("#\(cue.number)")
                                        Text(cue.time).monospacedDigit()
                                    }
                                    .font(.caption)
                                    .foregroundStyle(DeskTheme.secondaryText)
                                    .textSelection(.enabled)
                                    .frame(width: 196, alignment: .leading)
                                    .accessibilityHidden(true)
                                    TextField("字幕文字", text: $cue.text, axis: .vertical)
                                        .lineLimit(1...6)
                                        .textFieldStyle(.plain)
                                        .disabled(desk.busy)
                                        .focused($focusedCue, equals: cue.id)
                                        // 時間與序號列對輔助使用隱藏，名稱改由輸入框讀出序號與時間（PR #61）。
                                        .accessibilityLabel("字幕 \(cue.number)，\(cue.time)")
                                        .modifier(DeskFieldChrome(focused: focusedCue == cue.id))
                                }
                            }
                        }
                    }
                } else {
                    Text(draft.kind == "cleaned" ? "儲存後會更新目前的清洗稿，舊版保留；請重新檢查並確認清洗稿。" : "儲存為「人工訂正」版本，後續清洗交接會使用這份內容。原始稿與預清洗稿仍可對照。")
                        .font(.callout)
                        .foregroundStyle(DeskTheme.secondaryText)
                    TextEditor(text: $text)
                        .font(.system(size: 15))
                        .lineSpacing(6)
                        .scrollContentBackground(.hidden)
                        .focused($textFocused)
                        .modifier(DeskFieldChrome(focused: textFocused))
                        .disabled(desk.busy)
                        .accessibilityLabel(draft.kind == "cleaned" ? "清洗稿" : "人工訂正逐字稿")
                }
            }
        } footer: {
            VStack(alignment: .leading, spacing: 8) {
                if !error.isEmpty {
                    Text(error).font(.callout).foregroundStyle(DeskTheme.danger).textSelection(.enabled)
                    Button("複製目前修改") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(draft.kind == "srt" ? cues.map { "\($0.number)\n\($0.time)\n\($0.text)" }.joined(separator: "\n\n") : text, forType: .string)
                    }
                    .buttonStyle(DeskSecondaryButtonStyle())
                    .disabled(desk.busy)
                }
                HStack {
                    Text(draft.kind == "srt" ? "\(cues.count) 段字幕" : "\(text.count) 字")
                        .font(.caption)
                        .foregroundStyle(DeskTheme.secondaryText)
                    Spacer()
                    Button("取消") {
                        if dirty { confirmDiscard = true } else { desk.editor = nil }
                    }
                    .buttonStyle(DeskSecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
                    .disabled(desk.busy)
                    Button(desk.busy ? "儲存中…" : "儲存訂正") {
                        error = ""
                        desk.saveEdit(draft, text: text, cues: cues) { error = $0 }
                    }
                    .buttonStyle(DeskPrimaryButtonStyle())
                    .keyboardShortcut("s", modifiers: .command)
                    .disabled(desk.busy || !dirty)
                }
            }
        }
        .interactiveDismissDisabled(true)
        .onChange(of: dirty) { desk.hasUnsavedEdits = dirty }
        .onDisappear { desk.hasUnsavedEdits = false }
        .alert("放棄尚未儲存的修改？", isPresented: $confirmDiscard) {
            Button("繼續編輯", role: .cancel) {}
            Button("放棄修改", role: .destructive) { desk.hasUnsavedEdits = false; desk.editor = nil }
        } message: { Text("這次編輯的內容尚未儲存，已儲存的版本不受影響。") }
    }
}

struct RenameMeetingView: View {
    @ObservedObject var desk: Desk
    let draft: RenameDraft
    @State private var title: String
    @State private var error = ""
    @State private var confirmDiscard = false
    @FocusState private var titleFocused: Bool
    init(desk: Desk, draft: RenameDraft) {
        self.desk = desk
        self.draft = draft
        _title = State(initialValue: draft.title)
    }
    var body: some View {
        DeskDialog(title: "修改會議名稱",
                   subtitle: "更新清單與後續交接顯示的名稱，音檔及資料夾位置保持不變。",
                   width: 480) {
            VStack(alignment: .leading, spacing: 10) {
                TextField("會議名稱", text: $title)
                    .textFieldStyle(.plain)
                    .focused($titleFocused)
                    .modifier(DeskFieldChrome(focused: titleFocused))
                    .disabled(desk.busy)
                    .accessibilityLabel("會議名稱")
                if !error.isEmpty { Text(error).foregroundStyle(DeskTheme.danger).textSelection(.enabled) }
            }
        } footer: {
            HStack(spacing: 10) {
                Button("取消") {
                    if title != draft.title { confirmDiscard = true } else { desk.renameDraft = nil }
                }
                .buttonStyle(DeskSecondaryButtonStyle(fillsWidth: true))
                .keyboardShortcut(.cancelAction)
                .disabled(desk.busy)
                Button("儲存名稱") {
                    desk.call(["action": "rename", "folder": draft.folder, "title": title, "expected_title": draft.title], failed: { error = $0 }) { _ in
                        desk.hasUnsavedEdits = false
                        desk.renameDraft = nil
                        desk.notice = "會議名稱已更新。"
                        desk.refresh()
                    }
                }
                .buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true))
                .keyboardShortcut(.defaultAction)
                .disabled(desk.busy || title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || title == draft.title)
            }
        }
        .interactiveDismissDisabled(true)
        .onChange(of: title) { desk.hasUnsavedEdits = title != draft.title }
        .onDisappear { desk.hasUnsavedEdits = false }
        .alert("放棄名稱修改？", isPresented: $confirmDiscard) {
            Button("繼續編輯", role: .cancel) {}
            Button("放棄修改", role: .destructive) { desk.hasUnsavedEdits = false; desk.renameDraft = nil }
        }
    }
}

struct ImportView: View {
    @ObservedObject var desk: Desk
    @State var draft: [String: String]
    private enum Field { case title, time }
    @FocusState private var focusedField: Field?
    var body: some View {
        DeskDialog(title: "加入一場會議",
                   subtitle: URL(fileURLWithPath: draft["path"] ?? "").lastPathComponent,
                   width: 480) {
            VStack(alignment: .leading, spacing: 8) {
                Text("會議名稱").font(.caption).foregroundStyle(DeskTheme.secondaryText)
                TextField("會議名稱", text: Binding(get: { draft["title"] ?? "" }, set: { draft["title"] = $0 }))
                    .textFieldStyle(.plain)
                    .focused($focusedField, equals: .title)
                    .modifier(DeskFieldChrome(focused: focusedField == .title))
                    .accessibilityLabel("會議名稱")
                Text("錄音時間（台北時間）").font(.caption).foregroundStyle(DeskTheme.secondaryText).padding(.top, 8)
                TextField("YYYY-MM-DD HH:MM", text: Binding(get: { draft["meeting_time"] ?? "" }, set: { draft["meeting_time"] = $0 }))
                    .textFieldStyle(.plain)
                    .focused($focusedField, equals: .time)
                    .modifier(DeskFieldChrome(focused: focusedField == .time))
                    .accessibilityLabel("錄音時間（台北時間）")
                Text("偵測來源：" + (draft["time_source"] ?? "") + "。可在匯入前修正。")
                    .font(.caption)
                    .foregroundStyle(DeskTheme.secondaryText)
                Text("工具會保存音檔副本並建立會議資料夾，原檔仍留在原處。")
                    .font(.callout)
                    .foregroundStyle(DeskTheme.secondaryText)
                    .padding(.top, 6)
            }
        } footer: {
            HStack {
                Button("取消") { desk.importDraft = nil }
                    .buttonStyle(DeskSecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
                Spacer()
                Button("匯入會議") { desk.addAudio(draft) }
                    .buttonStyle(DeskPrimaryButtonStyle())
                    .keyboardShortcut(.defaultAction)
            }
        }
    }
}

private enum AgentSetupSegment: String, CaseIterable {
    case instruction
    case config
    case install

    var title: String {
        switch self {
        case .instruction: return "一句話指令"
        case .config: return "MCP 設定"
        case .install: return "安裝指令"
        }
    }
}

/// 日間軌道用淺灰藍、選取塊用白色，才看得出選了哪一段（對齊 AppearanceSwitcher）。
private struct AgentSegmentSwitcher: View {
    let segments: [AgentSetupSegment]
    @Binding var selection: AgentSetupSegment
    var reduceMotion: Bool
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        HStack(spacing: 2) {
            ForEach(segments, id: \.self) { option in
                Button {
                    select(option)
                } label: {
                    Text(option.title)
                        .font(.system(size: 12, weight: selection == option ? .semibold : .medium))
                        .foregroundStyle(selection == option ? DeskTheme.text : DeskTheme.secondaryText)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 6)
                        .background(selection == option ? selectedFill : Color.clear)
                        .clipShape(Capsule())
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(option.title)
                .accessibilityValue(selection == option ? "已選取" : "未選取")
                .accessibilityAddTraits(selection == option ? .isSelected : [])
            }
        }
        .padding(3)
        .background(trackFill)
        .clipShape(Capsule())
        .overlay(Capsule().strokeBorder(DeskTheme.hairline, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("指令類型")
        .focusable()
        .onMoveCommand(perform: moveSelection)
        .onKeyPress(.leftArrow) {
            moveSelection(.left)
            return .handled
        }
        .onKeyPress(.rightArrow) {
            moveSelection(.right)
            return .handled
        }
    }

    private var trackFill: Color {
        colorScheme == .dark ? DeskTheme.searchFill : DeskTheme.sidebarTop
    }

    private var selectedFill: Color {
        colorScheme == .dark ? DeskTheme.selectedMeeting : DeskTheme.card
    }

    private func select(_ option: AgentSetupSegment) {
        guard option != selection else { return }
        if reduceMotion { selection = option }
        else { withAnimation(.easeInOut(duration: 0.18)) { selection = option } }
    }

    private func moveSelection(_ direction: MoveCommandDirection) {
        guard let index = segments.firstIndex(of: selection) else { return }
        switch direction {
        case .left:
            select(segments[max(index - 1, 0)])
        case .right:
            select(segments[min(index + 1, segments.count - 1)])
        default:
            break
        }
    }
}

private struct AgentCopyLine: View {
    let title: String
    let value: String
    @Binding var copied: Bool
    @Binding var copyFailed: Bool
    @Binding var copyGeneration: Int
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private func copyValue() {
        copyGeneration += 1
        let generation = copyGeneration
        NSPasteboard.general.clearContents()
        let success = NSPasteboard.general.setString(value, forType: .string)
        copyFailed = !success
        deskSetCopied($copied, success, reduceMotion: reduceMotion)
        deskAnnounceCopy(success: success, failureMessage: "請手動複製這段內容。")
        guard success else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
            guard generation == copyGeneration else { return }
            deskSetCopied($copied, false, reduceMotion: reduceMotion)
        }
    }

    var body: some View {
        if !value.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                DeskInstructionBox(text: value, copied: copied, reduceMotion: reduceMotion,
                                   copyLabel: "複製\(title)", maxHeight: 168, onCopy: copyValue)
                if copyFailed {
                    Text("請手動複製這段內容。")
                        .font(.system(size: 12))
                        .foregroundStyle(DeskTheme.danger)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

/// 狀態卡用次要灰底，和下面白底指令框分開；測試連線改白底才看得出來。
private struct AgentStatusCard<Content: View>: View {
    @ViewBuilder var content: () -> Content
    var body: some View {
        content()
            .background(DeskTheme.secondaryFill)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

private struct AgentTestButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(DeskTheme.text)
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .background(DeskTheme.fieldFill)
            .clipShape(Capsule())
            .fixedSize(horizontal: true, vertical: false)
            .opacity(isEnabled ? (configuration.isPressed ? 0.82 : 1) : 0.45)
    }
}

private struct AgentSetupContent: View {
    @ObservedObject var desk: Desk
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var segment: AgentSetupSegment = .instruction
    @State private var testingConnection = false
    @State private var connectionTestFailed = false
    @State private var connectionTestMessage = ""
    @State private var pasteHintExpanded = false
    @State private var copied = false
    @State private var copyFailed = false
    @State private var copyGeneration = 0

    private var info: [String: Any] { desk.agentConnection }

    private var availableSegments: [AgentSetupSegment] {
        AgentSetupSegment.allCases.filter { !value(for: $0).isEmpty }
    }

    private func value(for segment: AgentSetupSegment) -> String {
        switch segment {
        case .instruction: return info["instruction"] as? String ?? ""
        case .config: return info["config_json"] as? String ?? ""
        case .install: return info["install_command"] as? String ?? ""
        }
    }

    private var statusText: String { info["status"] as? String ?? "尚未接上" }
    private var hintText: String { info["hint"] as? String ?? "" }

    private var statusDot: Color {
        switch statusText {
        case "已接上": return DeskTheme.connectedDot
        case "可以接上": return DeskTheme.progressDone
        default: return DeskTheme.secondaryText
        }
    }

    private func syncSegment() {
        let available = availableSegments
        if available.isEmpty { return }
        if !available.contains(segment) {
            segment = available.contains(.instruction) ? .instruction : available[0]
        }
    }

    private var testingNow: Bool { testingConnection && desk.busy }

    private var setupBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            AgentStatusCard {
                HStack(alignment: .center, spacing: 10) {
                    Circle()
                        .fill(statusDot)
                        .frame(width: 8, height: 8)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(statusText)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(DeskTheme.text)
                        if !hintText.isEmpty || testingNow || (connectionTestFailed && !connectionTestMessage.isEmpty) {
                            // 測試中沿用說明列高度，避免狀態卡變高帶出外層捲軸。
                            ZStack(alignment: .topLeading) {
                                Text(connectionTestFailed && !testingNow ? connectionTestMessage : hintText)
                                    .opacity(testingNow ? 0 : 1)
                                if testingNow {
                                    Text("測試中…")
                                }
                            }
                            .font(.system(size: 12))
                            .foregroundStyle(connectionTestFailed && !testingNow ? DeskTheme.danger : DeskTheme.secondaryText)
                            .fixedSize(horizontal: false, vertical: true)
                        }
                        if let lastSeen = info["last_seen"] as? String {
                            Text("上次連線：\(readableLocalTime(lastSeen))")
                                .font(.system(size: 11))
                                .foregroundStyle(DeskTheme.secondaryText)
                        }
                    }
                    Spacer(minLength: 8)
                    Button {
                        connectionTestFailed = false
                        connectionTestMessage = ""
                        testingConnection = true
                        desk.loadAgentConnection()
                    } label: {
                        HStack(spacing: 6) {
                            if testingNow {
                                ProgressView().controlSize(.small)
                            }
                            Text("測試連線")
                        }
                    }
                    .buttonStyle(AgentTestButtonStyle())
                    .disabled(desk.busy)
                    .accessibilityLabel(testingNow ? "測試連線，測試中" : "測試連線")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
            }
            if !availableSegments.isEmpty {
                AgentSegmentSwitcher(segments: availableSegments, selection: $segment, reduceMotion: reduceMotion)
                AgentCopyLine(title: segment.title, value: value(for: segment),
                              copied: $copied, copyFailed: $copyFailed, copyGeneration: $copyGeneration)
            }
            DisclosureGroup("貼到哪裡？", isExpanded: $pasteHintExpanded) {
                Text("Cursor：MCP 設定的 mcp.json。Codex：請助理加入 config.toml。Claude Desktop：claude_desktop_config.json。Claude Code：~/.claude.json 或專案的 .mcp.json。")
                    .font(.caption)
                    .foregroundStyle(DeskTheme.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .foregroundStyle(DeskTheme.text)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    var body: some View {
        // 平常內容不放 ScrollView，避免「永遠顯示捲軸」時整塊左移；只有放不下才捲。
        ViewThatFits(in: .vertical) {
            setupBody
            ScrollView {
                setupBody
            }
        }
        .frame(maxHeight: 480)
        .onAppear(perform: syncSegment)
        .onChange(of: desk.agentConnection["install_command"] as? String ?? "") { syncSegment() }
        .onChange(of: desk.agentConnection["instruction"] as? String ?? "") { syncSegment() }
        .onChange(of: desk.agentConnection["config_json"] as? String ?? "") { syncSegment() }
        .onChange(of: segment) {
            copied = false
            copyFailed = false
            copyGeneration += 1
        }
        .onChange(of: desk.busy) {
            if testingConnection && !desk.busy {
                // call() 先把 busy 設回 false，錯誤訊息稍後才寫入，所以下一輪再判斷成敗。
                DispatchQueue.main.async {
                    testingConnection = false
                    if let error = desk.error, !error.isEmpty {
                        connectionTestFailed = true
                        connectionTestMessage = error
                        AccessibilityNotification.Announcement(error).post()
                    } else {
                        connectionTestFailed = false
                        connectionTestMessage = ""
                        let status = desk.agentConnection["status"] as? String ?? "尚未接上"
                        let hint = desk.agentConnection["hint"] as? String ?? ""
                        AccessibilityNotification.Announcement(hint.isEmpty ? status : "\(status)。\(hint)").post()
                    }
                }
            }
        }
    }
}

struct SettingsView: View {
    @ObservedObject var desk: Desk
    @Environment(\.dismiss) var dismiss
    @State private var output = ""
    @State private var whisper = ""
    @State private var model = "medium"
    @State private var language = "auto"
    @State private var threads = 8
    @State private var confirmRootChange = false
    private enum Field { case output, whisper }
    @FocusState private var focusedField: Field?
    private func save() {
        desk.call(["action": "settings", "settings": ["output_root": output, "whisper_root": whisper, "model": model, "language": language, "threads": threads]]) { _ in
            dismiss()
            desk.load()
        }
    }
    var body: some View {
        DeskDialog(title: "本機設定",
                   subtitle: "預設自動偵測語言。繁體校正在後續清洗完成。",
                   width: 560) {
            // 拿掉 Form 後仍保留全部欄位與檢查列；展開進階時只捲中段（PR #61）。
            // 資料夾一組、模型與進階一組，組內用細線分隔；檢查結果橫排（PR #61）。
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    DeskGroupCard {
                        settingsField("會議資料夾", text: $output, field: .output)
                        Divider().overlay(DeskTheme.hairline)
                        settingsField("whisper.cpp 資料夾", text: $whisper, field: .whisper)
                    }
                    DeskGroupCard {
                        HStack {
                            Text("多語言模型").foregroundStyle(DeskTheme.secondaryText)
                            Spacer()
                            Picker("多語言模型", selection: $model) {
                                ForEach(["tiny", "base", "small", "medium", "large-v3"], id: \.self) { Text($0).tag($0) }
                            }
                            .labelsHidden()
                            .accessibilityLabel("多語言模型")
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        Divider().overlay(DeskTheme.hairline)
                        HStack {
                            Text("執行緒：\(threads)").foregroundStyle(DeskTheme.text)
                            Spacer()
                            Stepper("執行緒：\(threads)", value: $threads, in: 1...256)
                                .labelsHidden()
                                .accessibilityLabel("執行緒")
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        Divider().overlay(DeskTheme.hairline)
                        DisclosureGroup("進階：轉錄語言") {
                            Picker("語言", selection: $language) {
                                Text("自動偵測（預設）").tag("auto")
                                Text("中文").tag("zh")
                                Text("英文").tag("en")
                                Text("日文").tag("ja")
                                Text("韓文").tag("ko")
                            }
                            .accessibilityLabel("語言")
                            Text("中文為主的中英夾雜會議若被誤判，請改選中文。")
                                .font(.caption)
                                .foregroundStyle(DeskTheme.secondaryText)
                        }
                        .foregroundStyle(DeskTheme.text)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                    }
                    HStack(spacing: 12) {
                        ForEach(desk.checks.indices, id: \.self) { i in
                            Label(desk.checks[i]["name"] as? String ?? "", systemImage: desk.checks[i]["ok"] as? Bool == true ? "checkmark.circle.fill" : "exclamationmark.triangle")
                                .foregroundStyle(desk.checks[i]["ok"] as? Bool == true ? DeskTheme.confirmed : DeskTheme.danger)
                        }
                    }
                    Button("接上 AI 助理") {
                        dismiss()
                        DispatchQueue.main.async { desk.showAgentSetup = true }
                    }
                    .buttonStyle(DeskSecondaryButtonStyle())
                    .disabled(desk.busy)
                    Text("左側也有「接上 AI 助理」。這裡不用再展開。")
                        .font(.caption)
                        .foregroundStyle(DeskTheme.secondaryText)
                    Text("模型需已存在於 whisper.cpp/models。設定只套用新轉錄，不會重做既有逐字稿。變更會議資料夾會切換清單，不會搬移舊資料。")
                        .font(.caption)
                        .foregroundStyle(DeskTheme.secondaryText)
                }
            }
            .frame(maxHeight: 460)
        } footer: {
            HStack(spacing: 10) {
                Button("取消") { dismiss() }
                    .buttonStyle(DeskSecondaryButtonStyle(fillsWidth: true))
                Button("儲存") {
                    desk.call(["action": "settings_root_changed", "output_root": output]) { value in
                        if value["changed"] as? Bool == true { confirmRootChange = true }
                        else { save() }
                    }
                }
                .buttonStyle(DeskPrimaryButtonStyle(fillsWidth: true))
                .disabled(desk.busy)
            }
        }
        .onAppear {
            desk.loadAgentConnection()
            output = desk.settings["output_root"] as? String ?? ""
            whisper = desk.settings["whisper_root"] as? String ?? ""
            model = desk.settings["model"] as? String ?? "medium"
            language = desk.settings["language"] as? String ?? "auto"
            threads = desk.settings["threads"] as? Int ?? 8
        }
        .alert("切換會議資料夾？", isPresented: $confirmRootChange) {
            Button("切換並儲存") { save() }
            Button("取消", role: .cancel) {}
        } message: { Text("清單會顯示新位置的會議，原本的檔案不會搬動。") }
    }

    private func settingsField(_ label: String, text: Binding<String>, field: Field) -> some View {
        HStack {
            Text(label).foregroundStyle(DeskTheme.secondaryText)
            TextField(label, text: text)
                .textFieldStyle(.plain)
                .multilineTextAlignment(.trailing)
                .focused($focusedField, equals: field)
                .accessibilityLabel(label)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(focusedField == field ? DeskTheme.dropBorder : Color.clear, lineWidth: 2)
                .padding(2)
        )
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    static var desk: Desk?
    func applicationWillFinishLaunching(_ notification: Notification) {
        DeskAppearance.applyStoredPreference()
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if let desk = Self.desk, desk.hasUnsavedEdits {
            let alert = NSAlert()
            alert.messageText = "有尚未儲存的修改"
            alert.informativeText = "請回到編輯視窗儲存，或按取消放棄修改，再結束 App。"
            alert.runModal()
            return .terminateCancel
        }
        if let desk = Self.desk, desk.busy {
            let alert = NSAlert()
            alert.messageText = "目前仍有操作進行中"
            alert.informativeText = "請先取消轉錄並等候停止，或等待目前操作完成，再關閉工具。"
            alert.runModal()
            return .terminateCancel
        }
        return .terminateNow
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { sender.windows.first?.makeKeyAndOrderFront(nil) }
        return true
    }
}

#if !DESKTOP_UI_TEST
@main
struct MeetingDeskApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject var desk = Desk()
    var body: some Scene {
        WindowGroup("Meeting Desk") {
            ContentView(desk: desk)
                .onAppear {
                    AppDelegate.desk = desk
                    if let iconURL = Bundle.main.url(forResource: "MeetingDesk", withExtension: "icns"),
                       let icon = NSImage(contentsOf: iconURL) {
                        NSApp.applicationIconImage = icon
                    }
                    NSApp.setActivationPolicy(.regular)
                    NSApp.activate(ignoringOtherApps: true)
                    // Developer visual QA: captures only this app's own content view.
                    if let flag = CommandLine.arguments.firstIndex(of: "--snapshot"), CommandLine.arguments.count > flag + 1 {
                        let destination = CommandLine.arguments[flag + 1]
                        DispatchQueue.main.asyncAfter(deadline: .now() + 3) {
                            guard let view = NSApp.windows.first?.contentView,
                                  let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
                            view.cacheDisplay(in: view.bounds, to: bitmap)
                            if let data = bitmap.representation(using: .png, properties: [:]) { try? data.write(to: URL(fileURLWithPath: destination)) }
                        }
                    }
                }
                .onOpenURL { desk.inspect($0) }
        }.defaultSize(width: 1180, height: 790)
        .windowStyle(.hiddenTitleBar) // 讓紅黃綠燈與側欄「Meeting Desk」同一列，內容延伸到標題列（PR #60）。
        .commands {
            CommandGroup(replacing: .newItem) { Button("匯入音檔…", action: desk.chooseAudio).keyboardShortcut("o").disabled(desk.busy) }
            CommandGroup(replacing: .appSettings) { Button("設定…") { desk.showSettings = true }.keyboardShortcut(",").disabled(desk.busy) }
        }
    }
}
#endif

private final class OverflowMenuStore: ObservableObject {
    var targets: [MenuActionTarget] = []
}

private final class MenuActionTarget: NSObject {
    let handler: () -> Void
    init(_ handler: @escaping () -> Void) { self.handler = handler }
    @objc func invoke(_ sender: Any?) { handler() }
}

private struct OverflowMenuButton: NSViewRepresentable {
    // SwiftUI Menu 的 AX 名稱會停在「更多」；改用 NSButton 才能標成「更多操作」（PR #59）。
    let store: OverflowMenuStore
    let buildMenu: () -> NSMenu
    func makeCoordinator() -> Coordinator { Coordinator(store: store, buildMenu: buildMenu) }
    func makeNSView(context: Context) -> NSButton {
        let image = NSImage(systemSymbolName: "ellipsis.circle", accessibilityDescription: "更多操作") ?? NSImage()
        let button = NSButton(image: image, target: context.coordinator, action: #selector(Coordinator.showMenu(_:)))
        button.bezelStyle = .inline
        button.isBordered = false
        button.imagePosition = .imageOnly
        button.setButtonType(.momentaryChange)
        button.setAccessibilityLabel("更多操作")
        button.setAccessibilityTitle("更多操作")
        button.setAccessibilityRole(.menuButton)
        button.toolTip = "更多操作"
        return button
    }
    func updateNSView(_ button: NSButton, context: Context) {
        context.coordinator.store = store
        context.coordinator.buildMenu = buildMenu
        button.setAccessibilityLabel("更多操作")
        button.setAccessibilityTitle("更多操作")
        button.toolTip = "更多操作"
    }
    final class Coordinator: NSObject {
        var store: OverflowMenuStore
        var buildMenu: () -> NSMenu
        init(store: OverflowMenuStore, buildMenu: @escaping () -> NSMenu) {
            self.store = store
            self.buildMenu = buildMenu
        }
        @objc func showMenu(_ sender: NSButton) {
            let menu = buildMenu()
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height + 2), in: sender)
        }
    }
}

import Foundation

/// 會議記錄 Markdown 只拆成顯示區塊，不改寫來源檔（PR #62）。
struct MeetingNotesDocument: Equatable {
    var preamble: [MeetingNotesBlock]
    var title: String?
    var intro: [MeetingNotesBlock]
    var sections: [MeetingNotesSection]

    var isEmpty: Bool {
        title == nil && preamble.isEmpty && intro.isEmpty && sections.isEmpty
    }
}

struct MeetingNotesSection: Equatable {
    var heading: String
    var blocks: [MeetingNotesBlock]
}

struct MeetingNotesListItem: Equatable {
    var level: Int
    var ordered: Bool
    var number: Int?
    var todoChecked: Bool?
    var text: String
}

enum MeetingNotesBlock: Equatable {
    case paragraph(String)
    case subheading(level: Int, text: String)
    case list([MeetingNotesListItem])
    case code(String)
    case quote(String)
    case table(String)
    case thematicBreak
    case raw(String)
}

/// 第一個 `#` 當頁面標題，其後的 `##` 當段落。無法辨識的內容以原文留下，不能漏掉（PR #62）。
func parseMeetingNotesMarkdown(_ source: String) -> MeetingNotesDocument {
    let normalized = source
        .replacingOccurrences(of: "\r\n", with: "\n")
        .replacingOccurrences(of: "\r", with: "\n")
    if normalized.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        return MeetingNotesDocument(preamble: [], title: nil, intro: [], sections: [])
    }

    let lines = normalized.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
    let fenced = fencedLineMask(lines)

    var titleIndex: Int?
    var sectionStarts: [Int] = []
    for (index, line) in lines.enumerated() where !fenced[index] {
        guard let heading = atxHeading(line) else { continue }
        if heading.level == 1 && titleIndex == nil {
            titleIndex = index
        } else if heading.level == 2 {
            sectionStarts.append(index)
        }
    }
    // `#` 前面的 `##` 不能當段落起點，否則 intro 範圍會反過來讓 App 中止（PR #62）。
    if let titleIndex {
        sectionStarts.removeAll { $0 < titleIndex }
    }

    let firstSection = sectionStarts.first ?? lines.count
    let preambleEnd: Int
    let introStart: Int
    if let titleIndex {
        preambleEnd = titleIndex
        introStart = titleIndex + 1
    } else if sectionStarts.isEmpty {
        // 沒有標題也沒有 ## 時，正文只放 preamble，避免同一段再被當成縮排導言（PR #62）。
        preambleEnd = lines.count
        introStart = lines.count
    } else {
        // 沒有標題但有 ## 時，## 前的前言只走 intro，不要同時放進 preamble（PR #62）。
        preambleEnd = 0
        introStart = 0
    }
    let introEnd = max(introStart, firstSection)

    var sections: [MeetingNotesSection] = []
    for (offset, start) in sectionStarts.enumerated() {
        let end = offset + 1 < sectionStarts.count ? sectionStarts[offset + 1] : lines.count
        let heading = atxHeading(lines[start])?.text ?? lines[start]
        let body = Array(lines[(start + 1)..<end])
        let bodyFence = Array(fenced[(start + 1)..<end])
        sections.append(MeetingNotesSection(heading: heading, blocks: parseMeetingNotesBlocks(body, fenced: bodyFence)))
    }

    return MeetingNotesDocument(
        preamble: parseMeetingNotesBlocks(Array(lines[0..<preambleEnd]), fenced: Array(fenced[0..<preambleEnd])),
        title: titleIndex.flatMap { atxHeading(lines[$0])?.text },
        intro: parseMeetingNotesBlocks(Array(lines[introStart..<introEnd]), fenced: Array(fenced[introStart..<introEnd])),
        sections: sections
    )
}

func meetingNotesPlainText(_ document: MeetingNotesDocument) -> String {
    var parts: [String] = []
    func append(blocks: [MeetingNotesBlock]) {
        for block in blocks {
            switch block {
            case .paragraph(let text), .code(let text), .quote(let text), .table(let text), .raw(let text):
                parts.append(text)
            case .subheading(_, let text):
                parts.append(text)
            case .list(let items):
                parts.append(contentsOf: items.map(\.text))
            case .thematicBreak:
                break
            }
        }
    }
    append(blocks: document.preamble)
    if let title = document.title { parts.append(title) }
    append(blocks: document.intro)
    for section in document.sections {
        parts.append(section.heading)
        append(blocks: section.blocks)
    }
    return parts.joined(separator: "\n")
}

private func fencedLineMask(_ lines: [String]) -> [Bool] {
    var mask = Array(repeating: false, count: lines.count)
    var fence: String?
    for (index, line) in lines.enumerated() {
        if let current = fence {
            mask[index] = true
            if isClosingFence(line, fence: current) { fence = nil }
        } else if let opened = openingFence(line) {
            mask[index] = true
            fence = opened
        }
    }
    return mask
}

private func openingFence(_ line: String) -> String? {
    let trimmed = trimLeadingSpaces(line, max: 3)
    // 同一行的 ```程式碼``` 不是圍欄；反引號資訊字串也不能再開一段程式碼（PR #62）。
    if let fence = fenceRun(trimmed, mark: "`"), !trimmed.dropFirst(fence.count).contains("`") {
        return "```"
    }
    if fenceRun(trimmed, mark: "~") != nil { return "~~~" }
    return nil
}

private func isClosingFence(_ line: String, fence: String) -> Bool {
    let trimmed = trimLeadingSpaces(line, max: 3)
    let mark: Character = fence.hasPrefix("`") ? "`" : "~"
    guard let run = fenceRun(trimmed, mark: mark) else { return false }
    return trimmed.dropFirst(run.count).allSatisfy { $0 == " " || $0 == "\t" }
}

private func fenceRun(_ trimmed: String, mark: Character) -> String? {
    let run = String(trimmed.prefix(while: { $0 == mark }))
    return run.count >= 3 ? run : nil
}

private func parseMeetingNotesBlocks(_ lines: [String], fenced: [Bool]) -> [MeetingNotesBlock] {
    var blocks: [MeetingNotesBlock] = []
    var index = 0
    while index < lines.count {
        if lines[index].trimmingCharacters(in: .whitespaces).isEmpty {
            index += 1
            continue
        }
        if fenced[index] {
            let start = index
            index += 1
            while index < lines.count && fenced[index] { index += 1 }
            let rawLines = Array(lines[start..<index])
            let body = unfencedCodeBody(rawLines)
            blocks.append(.code(body.isEmpty ? rawLines.joined(separator: "\n") : body))
            continue
        }
        if let heading = atxHeading(lines[index]), heading.level >= 3 {
            blocks.append(.subheading(level: heading.level, text: heading.text))
            index += 1
            continue
        }
        if let heading = atxHeading(lines[index]), heading.level <= 2 {
            // 沒被當成頁面標題或段落的多餘 # / ## 仍以原文留下（PR #62）。
            blocks.append(.raw(lines[index]))
            index += 1
            continue
        }
        if isThematicBreak(lines[index]) {
            blocks.append(.thematicBreak)
            index += 1
            continue
        }
        if isQuoteLine(lines[index]) {
            var collected: [String] = []
            while index < lines.count && (isQuoteLine(lines[index]) || (!fenced[index] && lines[index].trimmingCharacters(in: .whitespaces).isEmpty && index + 1 < lines.count && isQuoteLine(lines[index + 1]))) {
                collected.append(stripQuoteMarker(lines[index]))
                index += 1
            }
            blocks.append(.quote(collected.joined(separator: "\n")))
            continue
        }
        if isTableLine(lines[index]) {
            var collected: [String] = []
            while index < lines.count && isTableLine(lines[index]) {
                collected.append(lines[index])
                index += 1
            }
            blocks.append(.table(collected.joined(separator: "\n")))
            continue
        }
        if listItem(lines[index]) != nil {
            var items: [MeetingNotesListItem] = []
            while index < lines.count {
                if lines[index].trimmingCharacters(in: .whitespaces).isEmpty {
                    if index + 1 < lines.count && listItem(lines[index + 1]) != nil {
                        index += 1
                        continue
                    }
                    break
                }
                guard let item = listItem(lines[index]) else { break }
                items.append(item)
                index += 1
            }
            blocks.append(.list(items))
            continue
        }
        if looksLikeHTML(lines[index]) || lines[index].contains("![") {
            var collected: [String] = [lines[index]]
            index += 1
            while index < lines.count && !lines[index].trimmingCharacters(in: .whitespaces).isEmpty && (looksLikeHTML(lines[index]) || lines[index].contains("![") || collected.last?.contains("![") == true) {
                collected.append(lines[index])
                index += 1
            }
            blocks.append(.raw(collected.joined(separator: "\n")))
            continue
        }

        var collected: [String] = [lines[index]]
        index += 1
        while index < lines.count {
            let line = lines[index]
            if line.trimmingCharacters(in: .whitespaces).isEmpty { break }
            if fenced[index] || openingFence(line) != nil { break }
            if atxHeading(line) != nil { break }
            if isThematicBreak(line) || isQuoteLine(line) || isTableLine(line) || listItem(line) != nil { break }
            if looksLikeHTML(line) || line.contains("![") { break }
            collected.append(line)
            index += 1
        }
        blocks.append(.paragraph(collected.joined(separator: "\n")))
    }
    return blocks
}

private func unfencedCodeBody(_ lines: [String]) -> String {
    guard let first = lines.first, openingFence(first) != nil else {
        return lines.joined(separator: "\n")
    }
    var body = Array(lines.dropFirst())
    if let last = body.last, let fence = openingFence(first), isClosingFence(last, fence: fence) {
        body.removeLast()
    }
    return body.joined(separator: "\n")
}

private func atxHeading(_ line: String) -> (level: Int, text: String)? {
    let trimmed = trimLeadingSpaces(line, max: 3)
    var level = 0
    var index = trimmed.startIndex
    while index < trimmed.endIndex && trimmed[index] == "#" && level < 6 {
        level += 1
        index = trimmed.index(after: index)
    }
    guard level > 0 else { return nil }
    if index < trimmed.endIndex && trimmed[index] != " " && trimmed[index] != "\t" { return nil }
    var text = String(trimmed[index...]).trimmingCharacters(in: .whitespaces)
    // 只有前面有空白的結尾 # 才是關閉序列；「導入 C#」要保留 #（PR #62）。
    if let closing = text.range(of: #"\s+#+\s*$"#, options: .regularExpression) {
        text.removeSubrange(closing)
        text = text.trimmingCharacters(in: .whitespaces)
    }
    return (level, text)
}

private func listItem(_ line: String) -> MeetingNotesListItem? {
    let indent = leadingIndent(line)
    let trimmed = String(line.drop(while: { $0 == " " || $0 == "\t" }))
    guard !trimmed.isEmpty else { return nil }

    var ordered = false
    var number: Int?
    var rest = ""
    if let first = trimmed.first, "-*+".contains(first) {
        let after = trimmed.dropFirst()
        guard after.first == " " || after.first == "\t" else { return nil }
        rest = String(after.drop(while: { $0 == " " || $0 == "\t" }))
    } else {
        var digits = ""
        var cursor = trimmed.startIndex
        while cursor < trimmed.endIndex && trimmed[cursor].isNumber {
            digits.append(trimmed[cursor])
            cursor = trimmed.index(after: cursor)
        }
        guard !digits.isEmpty, cursor < trimmed.endIndex, trimmed[cursor] == "." || trimmed[cursor] == ")" else { return nil }
        cursor = trimmed.index(after: cursor)
        guard cursor < trimmed.endIndex && (trimmed[cursor] == " " || trimmed[cursor] == "\t") else { return nil }
        ordered = true
        number = Int(digits)
        rest = String(trimmed[cursor...].drop(while: { $0 == " " || $0 == "\t" }))
    }

    var todo: Bool?
    if rest.hasPrefix("[ ]") {
        todo = false
        rest = String(rest.dropFirst(3)).trimmingCharacters(in: .whitespaces)
    } else if rest.lowercased().hasPrefix("[x]") {
        todo = true
        rest = String(rest.dropFirst(3)).trimmingCharacters(in: .whitespaces)
    }

    return MeetingNotesListItem(
        level: max(0, indent / 2),
        ordered: ordered,
        number: number,
        todoChecked: todo,
        text: rest
    )
}

private func isQuoteLine(_ line: String) -> Bool {
    trimLeadingSpaces(line, max: 3).hasPrefix(">")
}

private func stripQuoteMarker(_ line: String) -> String {
    var trimmed = trimLeadingSpaces(line, max: 3)
    if trimmed.hasPrefix(">") {
        trimmed.removeFirst()
        if trimmed.hasPrefix(" ") { trimmed.removeFirst() }
    }
    return trimmed
}

private func isTableLine(_ line: String) -> Bool {
    let trimmed = line.trimmingCharacters(in: .whitespaces)
    return trimmed.contains("|") && !trimmed.hasPrefix("```")
}

private func isThematicBreak(_ line: String) -> Bool {
    let trimmed = line.trimmingCharacters(in: .whitespaces)
    guard trimmed.count >= 3 else { return false }
    let marks = Set(trimmed.filter { $0 != " " })
    return marks == ["-"] || marks == ["*"] || marks == ["_"]
}

private func looksLikeHTML(_ line: String) -> Bool {
    let trimmed = line.trimmingCharacters(in: .whitespaces)
    return trimmed.hasPrefix("<") && trimmed.contains(">")
}

func meetingNotesContainsHTML(_ text: String) -> Bool {
    text.range(of: #"</?[A-Za-z][^>]*>"#, options: .regularExpression) != nil
}

func meetingNotesIsLinkDefinition(_ text: String) -> Bool {
    text.trimmingCharacters(in: .whitespaces).range(
        of: #"^\[[^\]]+\]:\s+\S+"#,
        options: .regularExpression
    ) != nil
}

func meetingNotesInlinePlainText(_ source: String) -> String {
    String(meetingNotesAttributedInline(source).characters)
}

/// 行內格式自己拆，避免系統 Markdown 吃掉中文粗體、連結定義，或把 `<` 當成 HTML（PR #62）。
/// 星號旁邊是空白時保留原文，避免把乘號或 `*.txt` 吃掉（PR #62）。
/// 反斜線只有後面接 ASCII 標點時才拿掉，路徑與 `\d+` 要保留（PR #62）。
func meetingNotesAttributedInline(_ source: String) -> AttributedString {
    if source.contains("![") || meetingNotesContainsHTML(source) || meetingNotesIsLinkDefinition(source) {
        return AttributedString(source)
    }
    return parseMeetingNotesInline(source)
}

private func parseMeetingNotesInline(_ source: String) -> AttributedString {
    var result = AttributedString()
    var index = source.startIndex
    while index < source.endIndex {
        if source[index] == "\\" {
            let next = source.index(after: index)
            if next < source.endIndex, isMeetingNotesASCIIPunctuation(source[next]) {
                result.append(AttributedString(String(source[next])))
                index = source.index(after: next)
                continue
            }
        }
        if source[index] == "`",
           let close = source[source.index(after: index)...].firstIndex(of: "`") {
            let code = String(source[source.index(after: index)..<close])
            if !code.isEmpty {
                var piece = AttributedString(code)
                piece.inlinePresentationIntent = .code
                result.append(piece)
                index = source.index(after: close)
                continue
            }
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "***", intents: [.stronglyEmphasized, .emphasized]) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "**", intents: [.stronglyEmphasized]) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "*", intents: [.emphasized]) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "___", intents: [.stronglyEmphasized, .emphasized], underscore: true) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "__", intents: [.stronglyEmphasized], underscore: true) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        // `__` 配對失敗時整段留下，不要再從第二個底線配成斜體（PR #62）。
        if source[index...].hasPrefix("__") {
            result.append(AttributedString("__"))
            index = source.index(index, offsetBy: 2)
            continue
        }
        if let consumed = consumeMeetingNotesEmphasis(source, at: index, marker: "_", intents: [.emphasized], underscore: true) {
            result.append(consumed.value)
            index = consumed.next
            continue
        }
        if source[index] == "[",
           let closeBracket = source[source.index(after: index)...].firstIndex(of: "]"),
           source.index(after: closeBracket) < source.endIndex,
           source[source.index(after: closeBracket)] == "(",
           let closeParen = source[source.index(closeBracket, offsetBy: 2)...].firstIndex(of: ")") {
            let label = String(source[source.index(after: index)..<closeBracket])
            let urlText = String(source[source.index(closeBracket, offsetBy: 2)..<closeParen])
            if let url = URL(string: urlText), let scheme = url.scheme?.lowercased(),
               ["http", "https", "mailto"].contains(scheme) {
                var piece = parseMeetingNotesInline(label)
                piece.link = url
                result.append(piece)
                index = source.index(after: closeParen)
                continue
            }
        }
        result.append(AttributedString(String(source[index])))
        index = source.index(after: index)
    }
    return result
}

private func consumeMeetingNotesEmphasis(
    _ source: String,
    at index: String.Index,
    marker: String,
    intents: [InlinePresentationIntent],
    underscore: Bool = false
) -> (value: AttributedString, next: String.Index)? {
    guard source[index...].hasPrefix(marker) else { return nil }
    // 單星號不能從 `**` 或 `***` 中間開始配對，否則 `2 ** 3 ** 2` 會被吃掉（PR #62）。
    if marker == "*" && (source[index...].hasPrefix("**")) { return nil }
    if marker == "**" && (source[index...].hasPrefix("***")) { return nil }
    if marker == "_" && (source[index...].hasPrefix("__")) { return nil }
    if marker == "__" && (source[index...].hasPrefix("___")) { return nil }
    let afterOpen = source.index(index, offsetBy: marker.count)
    guard afterOpen < source.endIndex, !source[afterOpen].isWhitespace else { return nil }
    if underscore, index > source.startIndex, isMeetingNotesWordCharacter(source[source.index(before: index)]) {
        return nil
    }
    var search = afterOpen
    while let close = findMeetingNotesMarker(source, from: search, marker: marker) {
        let inner = String(source[afterOpen..<close.lowerBound])
        let beforeClose = source.index(before: close.lowerBound)
        let afterClose = close.upperBound
        let closeOK = !inner.isEmpty
            && !source[beforeClose].isWhitespace
            && (!underscore || afterClose == source.endIndex || !isMeetingNotesWordCharacter(source[afterClose]))
        if closeOK {
            var value = parseMeetingNotesInline(inner)
            for intent in intents {
                value = applyMeetingNotesIntent(value, intent)
            }
            return (value, afterClose)
        }
        search = close.upperBound
        if search >= source.endIndex { break }
    }
    return nil
}

private func findMeetingNotesMarker(
    _ source: String,
    from search: String.Index,
    marker: String
) -> Range<String.Index>? {
    var index = search
    while index < source.endIndex {
        if marker == "*", source[index...].hasPrefix("**") {
            // 單星號找結尾時跳過 `**`，讓 `*a **b** c*` 能配到最後的單星號（PR #62）。
            index = source.index(index, offsetBy: min(2, source.distance(from: index, to: source.endIndex)))
            continue
        }
        if source[index...].hasPrefix(marker) {
            return index..<source.index(index, offsetBy: marker.count)
        }
        index = source.index(after: index)
    }
    return nil
}

private func isMeetingNotesASCIIPunctuation(_ character: Character) -> Bool {
    guard character.isASCII else { return false }
    return !character.isLetter && !character.isNumber && !character.isWhitespace
}

private func isMeetingNotesWordCharacter(_ character: Character) -> Bool {
    character.isLetter || character.isNumber
}

private func applyMeetingNotesIntent(
    _ value: AttributedString,
    _ intent: InlinePresentationIntent
) -> AttributedString {
    var copy = value
    for run in copy.runs {
        var existing = copy[run.range].inlinePresentationIntent ?? []
        existing.insert(intent)
        copy[run.range].inlinePresentationIntent = existing
    }
    return copy
}

private func leadingIndent(_ line: String) -> Int {
    var count = 0
    for character in line {
        if character == " " { count += 1 }
        else if character == "\t" { count += 4 }
        else { break }
    }
    return count
}

private func trimLeadingSpaces(_ line: String, max: Int) -> String {
    var remaining = max
    var index = line.startIndex
    while remaining > 0 && index < line.endIndex && line[index] == " " {
        remaining -= 1
        index = line.index(after: index)
    }
    return String(line[index...])
}

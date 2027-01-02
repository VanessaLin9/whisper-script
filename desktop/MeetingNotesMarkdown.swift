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
        } else if heading.level == 2 && (titleIndex == nil || index > titleIndex!) {
            sectionStarts.append(index)
        }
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
    let introEnd = firstSection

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
    if trimmed.hasPrefix("```") { return "```" }
    if trimmed.hasPrefix("~~~") { return "~~~" }
    return nil
}

private func isClosingFence(_ line: String, fence: String) -> Bool {
    trimLeadingSpaces(line, max: 3).hasPrefix(fence)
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
    while text.hasSuffix("#") {
        text.removeLast()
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

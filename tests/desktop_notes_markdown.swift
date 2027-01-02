// Compile with desktop/MeetingNotesMarkdown.swift. Parser checks only; no AppKit UI.
import Foundation

func expect(_ condition: Bool, _ message: String) {
    if !condition {
        fputs("FAIL \(message)\n", stderr)
        exit(1)
    }
    print("OK \(message)")
}

func joinedRaw(_ document: MeetingNotesDocument) -> String {
    meetingNotesPlainText(document)
}

@main
struct NotesMarkdownCheck {
    static func main() {
        let design = """
        # 社區讀書會籌備

        本次重點是確認活動流程、場地與時間已排定，會後仍待確認。

        ## 決議
        - 每月第一個週六下午舉辦，每次 90 分鐘
        - 前 60 分鐘導讀，後 30 分鐘自由討論

        ## 待辦事項
        - 整理工具檢查清單，下次會議提案
        - 製作報名表，並確認座位數量

        ## 待確認
        - 是否提供線上參加方式
        """
        let parsed = parseMeetingNotesMarkdown(design)
        expect(parsed.title == "社區讀書會籌備", "design title")
        expect(parsed.intro.count == 1, "design intro paragraph")
        expect(parsed.sections.map(\.heading) == ["決議", "待辦事項", "待確認"], "design section headings")
        if case .list(let items) = parsed.sections[0].blocks.first {
            expect(items.count == 2 && items.allSatisfy { $0.level == 0 && $0.todoChecked == nil }, "design first-level list")
        } else {
            expect(false, "design first section is a list")
        }

        let noTitle = parseMeetingNotesMarkdown("只有一段純文字，沒有標題。")
        expect(noTitle.title == nil && noTitle.sections.isEmpty, "plain text has no title")
        expect(joinedRaw(noTitle).contains("只有一段純文字"), "plain text is kept")
        expect(noTitle.preamble.count == 1 && noTitle.intro.isEmpty, "plain text is not duplicated")
        let noTitleWithSection = parseMeetingNotesMarkdown("前言\n\n## 只有二級\n- 項目甲\n")
        expect(noTitleWithSection.preamble.isEmpty && noTitleWithSection.intro.count == 1, "untitled preface stays once")

        let noSection = parseMeetingNotesMarkdown("# 只有標題\n\n後面沒有 ##。")
        expect(noSection.title == "只有標題", "title without sections")
        expect(joinedRaw(noSection).contains("後面沒有 ##。"), "body without sections is kept")

        let empty = parseMeetingNotesMarkdown("   \n")
        expect(empty.isEmpty, "empty file")

        let rich = """
        前言不能漏掉
        # 標題
        導言 **粗體** 與 *斜體* 以及 `code` 和 [連結](https://example.com)
        ## 很長很長很長很長很長的左欄小標不能截斷
        ### 右欄小標
        1. 第一項
        2. 第二項
           - 巢狀項目
        - [ ] 未完成
        - [x] 已完成
        > 引用文字
        | 欄 | 值 |
        | --- | --- |
        | A | B |
        ```
        print("keep")
        ```
        ![圖](https://example.com/a.png)
        <div>html</div>
        無法辨識的 ~~刪除線~~ 也要留下
        """
        let richDoc = parseMeetingNotesMarkdown(rich)
        let plain = joinedRaw(richDoc)
        for needle in ["前言不能漏掉", "標題", "導言", "很長很長很長很長很長的左欄小標不能截斷", "右欄小標", "第一項", "巢狀項目", "未完成", "已完成", "引用文字", "欄", "print(\"keep\")", "https://example.com/a.png", "<div>html</div>", "刪除線"] {
            expect(plain.contains(needle), "keeps \(needle)")
        }
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .subheading(_, let text) = $0 { return text == "右欄小標" }
            return false
        }) == true, "h3 stays in the section")
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .list(let items) = $0 { return items.contains(where: { $0.todoChecked == false }) && items.contains(where: { $0.todoChecked == true }) }
            return false
        }) == true, "todo states")
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .list(let items) = $0 { return items.contains(where: { $0.level > 0 && $0.text == "巢狀項目" }) }
            return false
        }) == true, "nested list level")
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .code(let text) = $0 { return text.contains("print") }
            return false
        }) == true, "code fence")
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .table = $0 { return true }
            return false
        }) == true, "table kept")
        expect(richDoc.sections.first?.blocks.contains(where: {
            if case .raw(let text) = $0 { return text.contains("![圖]") || text.contains("<div>") }
            return false
        }) == true, "image and html stay raw")

        let weird = parseMeetingNotesMarkdown("#\n##\n- \n```\nunterminated")
        expect(!joinedRaw(weird).isEmpty || weird.title != nil, "malformed markdown does not crash")

        var long = "# 長會議記錄\n\n"
        for i in 1...2000 {
            long += "## 段 \(i)\n- 項目 \(i)\n\n"
        }
        let longDoc = parseMeetingNotesMarkdown(long)
        expect(longDoc.sections.count == 2000, "2000 sections parse")
        expect(longDoc.sections.last?.heading == "段 2000", "last long heading")
    }
}

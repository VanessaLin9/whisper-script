"""打包路徑與內容的離線檢查。"""
import os
import shlex
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import platform_support as platform
from src.desktop.service import DesktopService
import src.desktop.service as service_module
import src.prompt_profiles as prompt_profiles
from src.prompt_profiles import default_prompt_notes_dir
from src.web_ui import __main__ as entry
from src.transcription.subprocess_runner import DefaultSubprocessRunner

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packaging'))
check_spec = importlib.util.spec_from_file_location('bundle_check', Path(__file__).resolve().parents[1] / 'packaging' / 'check_bundle.py')
check_bundle = importlib.util.module_from_spec(check_spec)
check_spec.loader.exec_module(check_bundle)


class PackagingTests(unittest.TestCase):
    def test_mac_notes_preview_selection_and_empty_state(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        meeting = source.split('struct Meeting: Identifiable {', 1)[1].split('struct SubtitleCue:', 1)[0]
        preview = source.split('func readPreview() {', 1)[1].split('func beginEdit()', 1)[0]
        quiet = source.split('func loadPreviewQuietly() {', 1)[1].split('func launchQuiet(', 1)[0]
        imported = source.split('func importNotes() {', 1)[1].split('func approve()', 1)[0]
        selection = source.split('.onChange(of: desk.selected) {', 1)[1].split('.onChange(of: desk.notesFormat)', 1)[0]
        picker = source.split('func previewTabs(_ meeting: Meeting) -> some View {', 1)[1].split('func previewTab(', 1)[0]

        self.assertIn('notes = value["notes"] as? Bool ?? false', meeting)
        priorities = [meeting.index(f'if {kind} {{ return "{kind}" }}') for kind in ('notes', 'corrected', 'prepared', 'raw')]
        self.assertEqual(priorities, sorted(priorities))
        self.assertIn('desk.previewKind = desk.meeting?.preferredPreviewKind ?? "prepared"', selection)
        self.assertLess(picker.index('previewTab("清洗稿", "cleaned")'), picker.index('previewTab("會議記錄", "notes"'))
        self.assertLess(picker.index('previewTab("會議記錄", "notes"'), picker.index('previewTab("時間軸", "srt")'))
        self.assertIn('enabled: meeting.notes', picker)
        self.assertIn('尚未產生會議記錄', picker)
        self.assertIn('if (value["meeting"] as? [String: Any])?["notes"] as? Bool == true', imported)
        self.assertIn('self.previewKind = "notes"', imported)
        self.assertIn('preview = ""', preview)
        self.assertIn('previewPath = ""', preview)
        self.assertIn('if kind == "notes" && !meeting.notes', preview)
        self.assertIn('self.selected == meeting.id, self.previewKind == kind', preview)
        self.assertIn('self.selected == meeting.id, self.previewKind == kind', quiet)

    def test_builtin_notes_formats_are_bundled(self):
        root = Path(__file__).resolve().parents[1]
        spec = (root / 'packaging' / 'meeting_desk.spec').read_text(encoding='utf-8')
        self.assertIn("'notes_formats'), 'src/notes_formats'", spec)
        for key in ('auto', 'standup', 'decision', 'interview', 'one-on-one'):
            self.assertTrue((root / 'src' / 'notes_formats' / f'{key}.md').is_file())

    def test_icons_use_small_artwork_and_stay_in_sync(self):
        root = Path(__file__).resolve().parents[1]
        assets = root / 'desktop' / 'assets'
        for name in ('MeetingDesk.png', 'MeetingDesk-small.png'):
            header = (assets / name).read_bytes()[:26]
            self.assertEqual(header[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual(int.from_bytes(header[16:20], 'big'), 1024)
            self.assertEqual(int.from_bytes(header[20:24], 'big'), 1024)
            self.assertEqual(header[25], 6)  # 要有透明背景
        self.assertEqual((assets / 'MeetingDesk.ico').read_bytes(),
                         (root / 'src' / 'web_ui' / 'static' / 'favicon.ico').read_bytes())
        iconset = (root / 'scripts' / 'make-iconset.sh').read_text(encoding='utf-8')
        self.assertIn('MeetingDesk-small.png', iconset)
        for script in ('scripts/build-desktop.sh', 'packaging/build_mac.sh'):
            self.assertIn('scripts/make-iconset.sh', (root / script).read_text(encoding='utf-8'))

    def test_long_transcripts_avoid_one_big_swiftui_text(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        body = source.split('func previewTranscriptBody(_ meeting: Meeting) -> some View {', 1)[1].split('var floatingNotices:', 1)[0]

        self.assertNotIn('Text(desk.preview)', body)
        self.assertIn('TranscriptText(text: desk.preview', body)
        self.assertRegex(body, r'LazyVStack\([^)]*\) \{\s*ForEach\(desk\.previewCues\)')

    def test_web_favicon_is_bundled_with_static_files(self):
        root = Path(__file__).resolve().parents[1]
        spec = (root / 'packaging' / 'meeting_desk.spec').read_text(encoding='utf-8')
        favicon = root / 'src' / 'web_ui' / 'static' / 'favicon.ico'
        self.assertTrue(favicon.is_file())
        self.assertGreater(favicon.stat().st_size, 0)
        self.assertIn("str(root / 'src' / 'web_ui' / 'static'), 'src/web_ui/static'", spec)

    def test_mac_sidebar_collapses_without_rebuilding_content(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        body = source.split('struct ContentView: View {', 1)[1].split('var sidebar: some View {', 1)[0]
        top_bar = source.split('func topBar(meeting: Meeting?) -> some View {', 1)[1].split('func detail(_ meeting: Meeting)', 1)[0]
        detail = source.split('func detail(_ meeting: Meeting) -> some View {', 1)[1].split('func organizePane(', 1)[0]
        notices = source.split('var floatingNotices: some View {', 1)[1].split('func floatingNotice(', 1)[0]
        preview_body = source.split('func previewBody(_ meeting: Meeting) -> some View {', 1)[1].split('var floatingNotices:', 1)[0]
        helpers = source.split('private struct WindowDragHandle:', 1)[1].split('struct TranscriptEditor:', 1)[0]

        self.assertIn('MeetingDesk.sidebarCollapsed', source)
        self.assertIn('@AppStorage(DeskSidebar.defaultsKey)', body)
        self.assertIn('sidebarCollapsed = false', body)
        self.assertIn('sidebar.left', helpers)
        self.assertIn('SidebarToggleButton(collapsed: sidebarCollapsed, action: toggleSidebar)', top_bar)
        self.assertIn('收合側欄', helpers)
        self.assertIn('展開側欄', helpers)
        self.assertIn('button.toolTip = label', helpers)
        self.assertIn('button.setAccessibilityLabel(label)', helpers)
        self.assertIn('button.setAccessibilityTitle(label)', helpers)
        self.assertNotIn('keyboardShortcut', helpers)
        self.assertIn('sidebarCollapsed ? 0 : DeskSidebar.expandedWidth', body)
        self.assertIn('.clipped()', body)
        self.assertIn('.allowsHitTesting(!sidebarCollapsed)', body)
        self.assertIn('.accessibilityHidden(sidebarCollapsed)', body)
        self.assertIn('.disabled(sidebarCollapsed)', body)
        self.assertIn('resignSidebarFocusIfNeeded()', body)
        self.assertIn('makeFirstResponder(nil)', body)
        self.assertNotIn('SidebarCollapsedGuard', source)
        self.assertNotIn('func loadCollapsed()', source)
        self.assertNotIn('static func persist(_ collapsed: Bool)', source)
        self.assertIn('.padding(.leading, sidebarCollapsed ? 10 : 0)', body)
        self.assertIn('accessibilityReduceMotion', body)
        self.assertIn('sidebarCollapsed ? 0 : DeskSidebar.expandedWidth', notices)
        self.assertIn('previewBody(meeting)', detail)
        self.assertIn('PreviewTabFade(kind: desk.previewKind)', detail)
        self.assertIn('fadeDuration: Double = 0.2', helpers)
        self.assertIn('.onChange(of: kind)', helpers)
        self.assertNotIn('.id(desk.previewKind)', detail)
        self.assertIn('parseMeetingNotesMarkdown(desk.preview)', preview_body)
        self.assertIn('windowIsFullScreen', top_bar)
        self.assertIn('trafficLightInset', top_bar)
        self.assertIn('standardWindowButton', helpers)
        self.assertIn('.fullScreen', helpers)
        self.assertIn('按左側「接上 AI 助理」', source)
        self.assertNotIn('standardWindowButton(.closeButton)?.isHidden = true', source)

    def test_mac_handoff_shows_selectable_instruction_and_copy_feedback(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        helpers = source.split('private func deskAnnounceCopy(', 1)[1].split('private struct HandoffSheet:', 1)[0]
        sheet = source.split('private struct HandoffSheet:', 1)[1].split('struct ContentView:', 1)[0]
        copy_ui = helpers + sheet
        self.assertIn('DeskDialog(title: handoff.title', sheet)
        self.assertIn('width: 480', sheet)
        self.assertIn('text: handoff.instruction', sheet)
        self.assertIn('.textSelection(.enabled)', copy_ui)
        self.assertIn('.lineSpacing(4)', copy_ui)
        self.assertIn('deskLegacyScrollerWidth', copy_ui)
        self.assertIn('preferredScrollerStyle', copy_ui)
        self.assertIn('needsLegacyScrollerGutter', copy_ui)
        self.assertIn('.onAppear(perform: copyInstruction)', sheet)
        self.assertIn('copied ? "checkmark" : "doc.on.doc"', copy_ui)
        self.assertIn('.opacity', copy_ui)
        self.assertIn('accessibilityLabel: copyLabel', copy_ui)
        self.assertIn('copyLabel: "複製指令"', sheet)
        self.assertIn('.now() + 1.8', sheet)
        self.assertIn('generation == copyGeneration', sheet)
        self.assertIn('AccessibilityNotification.Announcement', source)
        self.assertIn('DeskSecondaryButtonStyle(fillsWidth: true)', sheet)
        self.assertIn('DeskPrimaryButtonStyle(fillsWidth: true)', sheet)
        self.assertIn('keyboardShortcut(.defaultAction)', sheet)
        self.assertNotIn('再複製一次', sheet)
        self.assertNotIn('.buttonStyle(.borderedProminent)', sheet)

    def test_mac_agent_setup_dialogs_share_chrome_and_copy_guard(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        setup_sheet = source.split('.sheet(isPresented: $desk.showAgentSetup)', 1)[1].split('.sheet(isPresented: $desk.showAgentWizard)', 1)[0]
        wizard_sheet = source.split('.sheet(isPresented: $desk.showAgentWizard)', 1)[1].split('.sheet(item: $desk.editor)', 1)[0]
        copy_line = source.split('private struct AgentCopyLine:', 1)[1].split('private struct AgentSetupContent:', 1)[0]
        setup = source.split('private struct AgentSetupContent:', 1)[1].split('struct SettingsView:', 1)[0]
        copy_line_and_setup = copy_line + setup
        switcher = source.split('private struct AgentSegmentSwitcher:', 1)[1].split('private struct AgentCopyLine:', 1)[0]

        self.assertIn('DeskDialog(title: "接上 AI 助理"', setup_sheet)
        self.assertIn('width: 480', setup_sheet)
        self.assertIn('把下面的設定貼給 AI 助理，它會接上這台電腦的 Meeting Desk。可略過，不影響轉錄。', setup_sheet)
        self.assertIn('Button("關閉")', setup_sheet)
        self.assertIn('DeskPrimaryButtonStyle()', setup_sheet)
        self.assertIn('keyboardShortcut(.defaultAction)', setup_sheet)
        self.assertIn('DeskDialog(title: "接上 AI 助理"', wizard_sheet)
        self.assertIn('接上後，轉錄完就能請助理清洗。也可以稍後再做。', wizard_sheet)
        self.assertIn('Button("略過")', wizard_sheet)
        self.assertIn('Button("完成，開始使用")', wizard_sheet)
        self.assertIn('DeskSecondaryButtonStyle()', wizard_sheet)
        self.assertIn('DeskPrimaryButtonStyle()', wizard_sheet)
        self.assertNotIn('.buttonStyle(.borderedProminent)', setup_sheet)
        self.assertNotIn('.buttonStyle(.borderedProminent)', wizard_sheet)
        self.assertIn('copyGeneration', copy_line_and_setup)
        self.assertIn('generation == copyGeneration', copy_line)
        self.assertIn('.now() + 1.8', copy_line)
        self.assertIn('請手動複製這段內容。', copy_line)
        self.assertIn('DisclosureGroup("貼到哪裡？", isExpanded: $pasteHintExpanded)', setup)
        self.assertIn('.onChange(of: segment)', setup)
        self.assertIn('一句話指令', source)
        self.assertIn('上次連線：', setup)
        self.assertIn('測試連線', setup)
        self.assertIn('測試中…', setup)
        self.assertIn('ProgressView()', setup)
        self.assertIn('貼到哪裡？', setup)
        self.assertIn('availableSegments', setup)
        self.assertIn('accessibilityReduceMotion', setup)
        self.assertIn('AgentStatusCard', setup)
        self.assertIn('DeskTheme.secondaryFill', source.split('private struct AgentStatusCard', 1)[1].split('private struct AgentTestButtonStyle', 1)[0])
        self.assertIn('ViewThatFits(in: .vertical)', setup)
        self.assertIn('AccessibilityNotification.Announcement', setup)
        self.assertNotIn('DeskGroupCard {', setup)
        self.assertIn('"已選取"', switcher)
        self.assertIn('.focusable()', switcher)
        self.assertIn('.onKeyPress(.leftArrow)', switcher)
        self.assertIn('.onKeyPress(.rightArrow)', switcher)
        self.assertIn('DeskTheme.sidebarTop', switcher)
        self.assertIn('DeskTheme.card', switcher)
        self.assertIn('if !value.isEmpty', copy_line)

    def test_mac_next_action_uses_solid_primary_without_blink(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        self.assertNotIn('NextActionHighlight', source)
        self.assertNotIn('Color.orange', source)
        self.assertNotIn('TimelineView(.animation', source)
        primary = source.split('private struct DeskPrimaryButtonStyle:', 1)[1].split('private struct DeskSecondaryButtonStyle:', 1)[0]
        self.assertIn('DeskTheme.primaryFill', primary)
        self.assertIn('DeskTheme.primaryText', primary)
        self.assertIn('clipShape(Capsule())', primary)
        self.assertIn('configuration.isPressed ? 0.82 : 1', primary)
        self.assertIn('enum DeskTheme', source)
        self.assertIn('light: 0x505E7D, dark: 0xB2C5D5', source)
        self.assertIn('light: 0xFDFEFE, dark: 0x1C2029', source)

    def test_mac_settings_and_editor_dialogs_share_new_chrome(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        dialog = source.split('private struct DeskDialog<Middle: View, Footer: View>:', 1)[1].split('private struct DeskSheetChrome:', 1)[0]
        chrome = source.split('private struct DeskFieldChrome:', 1)[1].split('private struct DeskGroupCard', 1)[0]
        settings = source.split('struct SettingsView:', 1)[1].split('final class AppDelegate:', 1)[0]
        editor = source.split('struct TranscriptEditor:', 1)[1].split('struct RenameMeetingView:', 1)[0]
        rename = source.split('struct RenameMeetingView:', 1)[1].split('struct ImportView:', 1)[0]
        imported = source.split('struct ImportView:', 1)[1].split('private struct AgentCopyLine:', 1)[0]
        notes_format = source.split('private struct NotesFormatView:', 1)[1].split('private struct HandoffSheet:', 1)[0]
        details = source.split('private struct DeskFailureDetailsDialog:', 1)[1].split('private final class DeskFailureSheetWindow:', 1)[0]

        self.assertIn('DeskTheme.dialogFill', dialog)
        self.assertIn('presentationCornerRadius(20)', dialog)
        self.assertIn('DeskSheetChrome()', dialog)
        self.assertIn('.frame(maxHeight: 600)', dialog)
        self.assertIn('DeskTheme.fieldFill', chrome)
        self.assertIn('focused ? DeskTheme.dropBorder', chrome)
        for view in (settings, editor, rename, imported, notes_format, details):
            self.assertIn('DeskDialog(', view)
        self.assertIn('DeskPrimaryButtonStyle(fillsWidth: true)', settings)
        self.assertIn('DeskPrimaryButtonStyle()', editor)
        self.assertIn('DeskPrimaryButtonStyle(fillsWidth: true)', rename)
        self.assertIn('DeskPrimaryButtonStyle()', imported)
        self.assertIn('DeskPrimaryButtonStyle(fillsWidth: true)', notes_format)
        self.assertIn('DeskPrimaryButtonStyle()', details)
        self.assertIn('DeskSecondaryButtonStyle(fillsWidth: true)', settings)
        self.assertIn('DeskSecondaryButtonStyle()', editor)
        self.assertIn('DeskSecondaryButtonStyle(fillsWidth: true)', rename)
        self.assertIn('DeskSecondaryButtonStyle()', imported)
        self.assertIn('DeskSecondaryButtonStyle(fillsWidth: true)', notes_format)
        self.assertIn('DeskGroupCard {', settings)
        self.assertIn('HStack(spacing: 12)', settings)
        self.assertIn('HStack(alignment: .center, spacing: 12)', editor)
        self.assertIn('Text("格式名稱")', notes_format)
        self.assertIn('keyboardShortcut("s", modifiers: .command)', editor)
        self.assertIn('.disabled(desk.busy || !dirty)', editor)
        self.assertIn('title == draft.title', rename)
        self.assertIn('accessibilityLabel("字幕 \\(cue.number)，\\(cue.time)")', editor)
        self.assertNotIn('Form {', settings)
        self.assertNotIn('.buttonStyle(.borderedProminent)', settings)
        self.assertNotIn('.buttonStyle(.borderedProminent)', editor)
        self.assertNotIn('.buttonStyle(.borderedProminent)', rename)
        self.assertNotIn('.buttonStyle(.borderedProminent)', notes_format)

    def test_mac_progress_stays_visible_without_meeting_detail_or_during_reclean(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        welcome = source.split('var welcome: some View {', 1)[1].split('func nextStepText(', 1)[0]
        detail = source.split('func detail(_ meeting: Meeting) -> some View {', 1)[1].split('func organizePane(', 1)[0]
        organize = detail.split('if meeting.needsOrganization {', 1)[1].split('} else {', 1)[0]
        message = source.split('func actionBarMessage(_ meeting: Meeting) -> some View {', 1)[1].split('func actionBarControls(', 1)[0]
        controls = source.split('func actionBarControls(_ meeting: Meeting) -> some View {', 1)[1].split('var busyProgressBar:', 1)[0]
        progress = source.split('var busyProgressBar: some View {', 1)[1].split('var pendingNotesOptions:', 1)[0]
        inspect = source.split('func inspect(_ url: URL) {', 1)[1].split('func addAudio(', 1)[0]

        self.assertIn('if desk.busy {', welcome)
        self.assertIn('busyProgressBar', welcome)
        self.assertIn('if desk.busy {', organize)
        self.assertIn('busyProgressBar', organize)
        self.assertIn('Button("取消轉錄")', progress)
        self.assertIn('desk.processing ? desk.progress : "處理中…"', progress)
        self.assertLess(message.index('if desk.busy {'), message.index('else if recleaning {'))
        self.assertLess(controls.index('if desk.busy {'), controls.index('else if recleaning {'))
        self.assertIn('Button("取消轉錄")', controls)
        self.assertIn('self.selected = meeting["id"] as? String', inspect)
        self.assertIn('self.run()', inspect)
        self.assertNotIn('self.refresh()', inspect)

    def test_mac_cleaned_import_keeps_job_and_file_actions_independent(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        job_import = source.split('func importCleanJob() {', 1)[1].split('func importCleanedFile() {', 1)[0]
        file_import = source.split('func importCleanedFile() {', 1)[1].split('func importNotes() {', 1)[0]
        finish = source.split('func finishCleanedImport() {', 1)[1].split('func importCleanJob() {', 1)[0]
        detail = source.split('func detail(_ meeting: Meeting) -> some View {', 1)[1].split('func step(', 1)[0]
        notes_format = source.split('private struct NotesFormatView:', 1)[1].split('private func deskAnnounceCopy(', 1)[0]
        stage_actions = source.split('func meetingStageActions(_ meeting: Meeting) -> some View {', 1)[1].split('func step(', 1)[0]
        overflow = source.split('func overflowNSMenu(_ meeting: Meeting) -> NSMenu {', 1)[1].split('func addMenuItem(', 1)[0]

        self.assertIn('["action": "import_job", "folder": selected]', job_import)
        self.assertNotIn('failed:', job_import)
        self.assertNotIn('NSOpenPanel', job_import)
        self.assertNotIn('meeting?.cleaned', job_import)
        self.assertIn('NSOpenPanel()', file_import)
        self.assertIn('["action": "import_cleaned", "folder": selected, "path": url.path]', file_import)
        self.assertNotIn('failed:', file_import)
        self.assertNotIn('import_job', file_import)
        self.assertNotIn('meeting?.cleaned', file_import)
        self.assertIn('previewKind = "cleaned"', finish)
        self.assertIn('refresh()', finish)
        self.assertIn('Button("匯入清洗工作結果", action: desk.importCleanJob)', stage_actions)
        self.assertIn('addMenuItem(menu, "從本機 TXT 匯入"', overflow)
        self.assertIn('addMenuItem(menu, "匯入清洗工作結果"', overflow)
        self.assertNotIn('meeting.cleaned ? "重新檢查清洗稿" : "匯入清洗稿"', detail)
        self.assertIn('case .hasNotes:', stage_actions)
        self.assertIn('Button("準備會議記錄交接") { desk.handoff(summary: true) }', stage_actions)
        self.assertNotIn('NextActionHighlight(active: !meeting.notes)', source)
        self.assertIn('case .pendingNotes:', stage_actions)
        self.assertIn('DeskPrimaryButtonStyle()', stage_actions)
        has_notes = stage_actions.split('case .hasNotes:', 1)[1]
        self.assertIn('DeskSecondaryButtonStyle()', has_notes)
        self.assertNotIn('DeskPrimaryButtonStyle()', has_notes)
        self.assertIn('.onChange(of: name) {', notes_format)
        self.assertIn('.onChange(of: desk.busy) {', notes_format)
        self.assertNotIn('.onChange(of: name) { value in', notes_format)
        self.assertNotIn('.onChange(of: desk.busy) { busy in', notes_format)
        self.assertNotIn('onChange(of:perform:)', source)

    def test_mac_meeting_list_follows_disk_and_agent_entry_is_visible(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        quiet = source.split('func launchQuiet(', 1)[1].split('func readPreview(', 1)[0]
        self.assertIn('func refreshMeetingsQuietly()', source)
        self.assertIn('timeInterval: 5', source)
        self.assertIn('makeFileSystemObjectSource', source)
        self.assertIn('O_EVTONLY', source)
        self.assertIn('readableLocalTime', source)
        self.assertIn('ISO8601DateFormatter', source)
        self.assertIn('TimeZone.current', source)
        self.assertIn('TimeZone.current.identifier', source)
        self.assertIn('yyyy/MM/dd HH:mm:ss', source)
        self.assertIn('transcriptionLanguageLabel', source)
        self.assertIn('Label("本機設定", systemImage: "gearshape")', source)
        self.assertIn('"接上 AI 助理"', source)
        self.assertIn('還沒接上 AI 助理', source)
        self.assertIn('MeetingDesk.agentHintDismissed', source)
        self.assertNotIn('繁體中文與英文', source)
        self.assertNotIn('self.busy = true', quiet)

    def test_mac_appearance_switch_defaults_to_auto_and_applies_app_appearance(self):
        source = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        sidebar = source.split('var sidebar: some View {', 1)[1].split('var welcome: some View {', 1)[0]
        switcher = source.split('private struct AppearanceSwitcher:', 1)[1].split('private struct DeskPrimaryButtonStyle:', 1)[0]
        appearance = source.split('enum DeskAppearance {', 1)[1].split('func sidebarDateLabel(', 1)[0]

        self.assertIn('MeetingDesk.appearancePreference', source)
        self.assertIn('return .auto', appearance)
        self.assertIn('NSApp.appearance = appearance', appearance)
        self.assertIn('NSAppearance(named: .aqua)', appearance)
        self.assertIn('NSAppearance(named: .darkAqua)', appearance)
        self.assertIn('accessibilityDisplayShouldReduceMotion', appearance)
        self.assertIn('AppearanceSwitcher(desk: desk)', sidebar)
        self.assertLess(sidebar.index('AppearanceSwitcher(desk: desk)'), sidebar.index('音訊留在這台 Mac'))
        self.assertIn('.accessibilityLabel("外觀")', switcher)
        self.assertIn('case day', source)
        self.assertIn('return "日間"', source)
        self.assertIn('return "夜間"', source)
        self.assertIn('return "自動"', source)
        self.assertIn('"已選取"', switcher)
        self.assertIn('.focusable()', switcher)
        self.assertIn('.onKeyPress(.leftArrow)', switcher)
        self.assertIn('.onKeyPress(.rightArrow)', switcher)
        self.assertIn('.onMoveCommand(perform: moveSelection)', switcher)
        self.assertNotIn('.disabled(desk.busy)', switcher)
        self.assertIn('applicationWillFinishLaunching', source)
        self.assertIn('DeskTheme.sidebarTop', switcher)
        self.assertIn('DeskTheme.card', switcher)
        self.assertIn('DeskTheme.searchFill', switcher)
        self.assertIn('DeskTheme.selectedMeeting', switcher)
        self.assertIn('overlay.convert(originInWindow, from: nil)', appearance)
        self.assertIn('isGeometryFlipped', appearance)

    def test_development_paths_and_env_remain_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / 'repo'
            repo.mkdir()
            (repo / '.env').write_text('MEETING_RECORDS_DIR=' + shlex.quote((base / 'meetings').as_posix()) + '\n', encoding='utf-8')
            with patch.object(platform, 'is_frozen', return_value=False), \
                 patch.object(prompt_profiles, 'is_frozen', return_value=False), \
                 patch.object(service_module, 'is_frozen', return_value=False), \
                 patch.object(platform, 'is_windows', return_value=False), \
                 patch.dict(os.environ, {'PROMPT_NOTES_DIR': str(base / 'notes'),
                                         'WHISPER_SCRIPT_CONFIG_DIR': str(base / 'config'),
                                         'WHISPER_SCRIPT_DATA_DIR': str(base / 'data')}):
                self.assertEqual(platform.config_dir(repo), base / 'config')
                self.assertEqual(platform.data_dir(repo), base / 'data')
                self.assertEqual(default_prompt_notes_dir(), (base / 'notes').resolve())
                self.assertEqual(DesktopService(repo).root, (base / 'meetings').resolve())

    def test_isolated_config_overrides_repo_env_for_mac_app_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / 'repo'
            repo.mkdir()
            (repo / '.env').write_text('MEETING_RECORDS_DIR=' + str(base / 'other'), encoding='utf-8')
            config = base / 'config'
            config.mkdir()
            (config / 'desktop_settings.json').write_text(
                json.dumps({'output_root': str(base / 'test-meetings')}), encoding='utf-8')
            with patch.object(platform, 'is_frozen', return_value=False), \
                 patch.object(service_module, 'is_frozen', return_value=False), \
                 patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(config)}):
                self.assertEqual(DesktopService(repo).root, (base / 'test-meetings').resolve())

    def test_frozen_mac_ignores_repo_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / 'repo'
            repo.mkdir()
            (repo / '.env').write_text('MEETING_RECORDS_DIR=' + str(base / 'wrong'), encoding='utf-8')
            expected = base / 'Library' / 'Application Support' / 'Meeting Desk'
            with patch.object(platform, 'is_frozen', return_value=True), \
                 patch.object(prompt_profiles, 'is_frozen', return_value=True), \
                 patch.object(service_module, 'is_frozen', return_value=True), \
                 patch.object(platform, 'is_macos', return_value=True), \
                 patch.object(platform, 'is_windows', return_value=False), \
                 patch.object(Path, 'home', return_value=base), \
                 patch.dict(os.environ, {'PROMPT_NOTES_DIR': str(base / 'wrong'),
                                         'WHISPER_SCRIPT_CONFIG_DIR': str(base / 'wrong'),
                                         'WHISPER_SCRIPT_DATA_DIR': str(base / 'wrong')}):
                self.assertEqual(platform.config_dir(repo), expected)
                self.assertEqual(platform.data_dir(repo), expected)
                self.assertEqual(default_prompt_notes_dir(), expected / 'prompt_notes')
                self.assertEqual(DesktopService(repo).root, (base / 'MeetingRecords').resolve())
                self.assertFalse((expected / 'desktop_settings.json').exists())

    def test_frozen_windows_uses_known_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(platform, 'is_frozen', return_value=True), \
                 patch.object(platform, 'is_macos', return_value=False), \
                 patch.object(platform, 'is_windows', return_value=True), \
                 patch.object(platform, '_windows_documents', return_value=base / 'Documents'), \
                 patch.dict(os.environ, {'APPDATA': str(base / 'roaming'),
                                         'LOCALAPPDATA': str(base / 'local')}, clear=False):
                self.assertEqual(platform.default_meeting_root(), base / 'Documents' / 'MeetingRecords')
                self.assertEqual(platform.config_dir(base), base / 'roaming' / 'WhisperScript')
                self.assertEqual(platform.data_dir(base), base / 'local' / 'WhisperScript')

    def test_bundle_rejects_private_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'src').mkdir()
            (root / 'src' / 'app.py').write_text('ok', encoding='utf-8')
            self.assertEqual(check_bundle.check_bundle(root), [])
            for name in ('.env', '.env.secret', '.local/secret', 'prompt_notes/note.md',
                         'tests/test.py', 'MeetingRecords/audio.wav', 'ggml-small.bin'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('private', encoding='utf-8')
            self.assertEqual(len(check_bundle.check_bundle(root)), 7)

    def test_frozen_windows_bundle_candidates_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relative in ('bin/ffmpeg.exe', 'bin/ffprobe.exe', 'whisper/build/bin/whisper-cli.exe'):
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'fake')
            with patch.object(platform, 'is_windows', return_value=True), patch.object(platform, 'is_frozen', return_value=True), patch.object(sys, 'executable', str(root / 'Meeting Desk Web.exe')), patch.object(platform.shutil, 'which', return_value=str(root / 'other.exe')):
                self.assertEqual(platform.find_executable('ffmpeg'), (root / 'bin/ffmpeg.exe').resolve())
                self.assertEqual(platform.find_executable('ffprobe'), (root / 'bin/ffprobe.exe').resolve())
                self.assertEqual(platform.find_executable('whisper-cli'), (root / 'whisper/build/bin/whisper-cli.exe').resolve())
                extra = root / 'extra.exe'
                extra.write_bytes(b'x')
                self.assertEqual(platform.find_executable('ffmpeg', explicit=extra), extra.resolve())

    def test_development_self_test(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(Path(tmp) / 'config'), 'WHISPER_SCRIPT_DATA_DIR': str(Path(tmp) / 'data'), 'MEETING_RECORDS_DIR': str(Path(tmp) / 'meetings')}):
            try:
                self.assertEqual(entry.main(['--self-test']), 0)
            except PermissionError:
                self.skipTest('sandbox 不允許 loopback socket')

    def test_frozen_windows_self_test_rejects_path_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(entry, 'is_frozen', return_value=True), \
                 patch.object(entry, 'is_windows', return_value=True), \
                 patch.object(sys, 'executable', str(root / 'Meeting Desk Web.exe')), \
                 patch.object(entry, 'find_executable', return_value=root / 'path/ffmpeg.exe'):
                self.assertEqual(entry.main(['--self-test']), 1)

    def test_frozen_self_test_checks_setup_and_first_run(self):
        from src.web_ui import __main__ as entry
        class Response:
            status = 200
            def __init__(self, payload):
                self.payload = payload
            def read(self):
                return json.dumps(self.payload).encode()
        class Connection:
            def __init__(self, *args, **kwargs):
                pass
            def request(self, method, path, headers):
                self.path, self.headers = path, headers
            def getresponse(self):
                if self.path == '/api/model/status':
                    result = Response({})
                    result.status = 401
                    return result
                if self.headers['Host'] == 'invalid.example':
                    result = Response({})
                    result.status = 403
                    return result
                if self.path == '/api/setup':
                    self_test_headers.append(self.headers)
                    return Response(setup)
                return Response({})
            def close(self):
                pass
        setup = {'frozen': True, 'wizard': True}
        self_test_headers = []
        server = types.SimpleNamespace(server_port=12345, token='fixture-token',
                                       serve_forever=lambda: None, shutdown=lambda: None,
                                       server_close=lambda: None)
        with patch.object(entry, 'is_frozen', return_value=True), \
             patch.object(entry, 'is_windows', return_value=False), \
             patch.object(entry, 'WebServer', return_value=server), \
             patch.object(entry.http.client, 'HTTPConnection', Connection):
            self.assertEqual(entry.main(['--self-test', '--expect-first-run']), 0)
            self.assertEqual(self_test_headers[-1]['X-Meeting-Desk-Token'], server.token)
            setup['wizard'] = False
            self.assertEqual(entry.main(['--self-test', '--expect-first-run']), 1)
            self.assertEqual(entry.main(['--self-test']), 0)
            setup['frozen'] = False
            self.assertEqual(entry.main(['--self-test']), 1)

    def test_window_flags_are_windows_only(self):
        with patch.object(platform, 'is_windows', return_value=True):
            self.assertEqual(platform.subprocess_window_flags()['creationflags'],
                             getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
        with patch.object(platform, 'is_windows', return_value=False):
            self.assertEqual(platform.subprocess_window_flags(), {})

    def test_runner_and_ffprobe_pass_windows_creationflags(self):
        flags = {'creationflags': 0x08000000}
        proc = Mock(stdout=io.StringIO(''), stderr=io.StringIO(''))
        proc.wait.return_value = 0
        proc.poll.return_value = 0
        with patch('src.transcription.subprocess_runner.subprocess_window_flags', return_value=flags), \
             patch('src.transcription.subprocess_runner.subprocess.Popen', return_value=proc) as run:
            DefaultSubprocessRunner().run(['fake'])
            self.assertEqual(run.call_args.kwargs['creationflags'], flags['creationflags'])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / 'audio.wav'
            audio.write_bytes(b'fake')
            with patch('src.desktop.service.subprocess_window_flags', return_value=flags), \
                 patch('src.desktop.service.find_executable', return_value=base / 'ffprobe'), \
                 patch('src.desktop.service.subprocess.run', return_value=types.SimpleNamespace(stdout='{}')) as run, \
                 patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(base / 'config'),
                                         'WHISPER_SCRIPT_DATA_DIR': str(base / 'data')}):
                DesktopService(base, {'output_root': str(base / 'meetings')}).inspect_audio(str(audio))
                self.assertEqual(run.call_args.kwargs['creationflags'], flags['creationflags'])

    def test_second_instance_is_rejected_and_lock_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'WHISPER_SCRIPT_DATA_DIR': tmp}), \
                 patch.object(platform, 'is_frozen', return_value=False), \
                 patch.dict(sys.modules, {'webview': types.SimpleNamespace()}), \
                 patch.object(entry, 'WebServer') as server:
                with platform.file_lock(Path(tmp) / 'meeting-desk.instance.lock'):
                    self.assertEqual(entry.main(['--app']), 1)
                server.assert_not_called()
                with platform.file_lock(Path(tmp) / 'meeting-desk.instance.lock'):
                    pass

    def test_window_closing_without_active_process_allows_close(self):
        closing, window, server = self._run_fake_window(active=False)
        self.assertIsNot(closing(), False)
        window.run_js.assert_not_called()
        window.evaluate_js.assert_not_called()
        server.cancel_processes.assert_called()

    def test_window_closing_during_process_asks_without_waiting(self):
        closing, window, _ = self._run_fake_window(active=True)
        run_js_started = threading.Event()
        release_run_js = threading.Event()
        closing_done = threading.Event()
        threads = {}
        def blocking_run_js(script):
            threads['run_js'] = threading.current_thread()
            run_js_started.set()
            release_run_js.wait(2)
        def call_closing():
            threads['closing'] = threading.current_thread()
            threads['result'] = closing()
            closing_done.set()
        window.run_js.side_effect = blocking_run_js
        caller = threading.Thread(target=call_closing)
        try:
            caller.start()
            self.assertTrue(run_js_started.wait(2))
            self.assertTrue(closing_done.wait(1))
            self.assertIs(threads['result'], False)
            self.assertIsNot(threads['run_js'], threads['closing'])
            self.assertIs(closing(), False)
            window.run_js.assert_called_once_with('window.meetingDeskConfirmClose()')
            window.evaluate_js.assert_not_called()
        finally:
            release_run_js.set()
            caller.join(2)

    def test_confirmed_close_cancels_process_then_allows_close(self):
        closing, window, server = self._run_fake_window(active=True)
        calls = []
        server.cancel_processes.side_effect = lambda: calls.append('cancel')
        self.assertIs(closing(), False)
        self.assertTrue(window.run_js_called.wait(2))
        server.window_controls['close']()
        self.assertEqual(calls, ['cancel'])
        self.assertIsNot(closing(), False)
        window.run_js.assert_called_once()
        window.expose.assert_not_called()

    def test_cancelled_close_allows_another_confirmation(self):
        closing, window, server = self._run_fake_window(active=True)
        self.assertIs(closing(), False)
        self.assertTrue(window.run_js_called.wait(2))
        self.assertIs(closing(), False)
        window.run_js.assert_called_once()
        server.window_controls['cancel_close']()
        self.assertIs(closing(), False)
        self.assertTrue(window.second_run_js_called.wait(2))
        self.assertEqual(window.run_js.call_count, 2)

    def _run_fake_window(self, active):
        class ClosingEvent:
            def __iadd__(self, handler):
                self.handler = handler
                return self

        event = ClosingEvent()
        window = Mock()
        window.run_js_called = threading.Event()
        window.second_run_js_called = threading.Event()
        def record_run_js(script):
            if window.run_js.call_count == 1:
                window.run_js_called.set()
            else:
                window.second_run_js_called.set()
        window.run_js.side_effect = record_run_js
        window.events.closing = event
        server = Mock()
        server.url = 'http://127.0.0.1:7777/'
        server.has_active_process.return_value = active
        webview = Mock()
        webview.create_window.return_value = window
        entry._serve_app(server, webview)
        return event.handler, window, server

    def test_other_value_error_is_not_reported_as_second_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'WHISPER_SCRIPT_DATA_DIR': tmp}), \
                 patch.dict(sys.modules, {'webview': types.SimpleNamespace()}), \
                 patch.object(entry, 'WebServer', side_effect=ValueError('server failure')), \
                 patch.object(entry, '_show_instance_busy') as busy:
                with self.assertRaisesRegex(ValueError, 'server failure'):
                    entry.main(['--app'])
                busy.assert_not_called()

    def test_mac_transcription_glass_reads_structured_progress(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        runner = (root / 'tests' / 'run_tests.sh').read_text(encoding='utf-8')
        progress = source.split('if event["type"] as? String == "progress" {', 1)[1].split('process.waitUntilExit()', 1)[0]
        pane = source.split('private struct TranscriptionProgressPane:', 1)[1].split('private struct MeetingDeskWindowChrome:', 1)[0]
        notes_at = runner.index('Checking Mac meeting notes Markdown parser...')
        progress_at = runner.index('Checking Mac transcription progress rules...')

        self.assertIn('event["percent"]', progress)
        self.assertIn('event["remaining_minutes"]', progress)
        self.assertNotIn('message.contains("%")', progress)
        self.assertIn('applyTranscriptionProgress(', progress)
        self.assertIn('generation == self.callGeneration', progress)
        self.assertIn('transcription.stopping', progress)
        self.assertIn('transcriptionVisibleProgress(', progress)
        self.assertIn('transcriptionProgressMessage(', progress)
        self.assertIn('正在停止並保留音檔', source)
        self.assertIn('transcriptionCompletionResetsPreview(', source)
        self.assertIn('holdTranscriptionProgress(', source)
        self.assertIn('transcriptionHoldShouldClear(', source)
        detail = source.split('func detail(_ meeting: Meeting) -> some View {', 1)[1].split('func organizePane(', 1)[0]
        self.assertIn('previewBody(meeting)', detail)
        self.assertIn('.opacity(hidesPreviewChrome(meeting: meeting, transcription: desk.transcription) ? 0 : 1)', detail)
        self.assertIn('.accessibilityHidden(hidesPreviewChrome(meeting: meeting, transcription: desk.transcription))', detail)
        self.assertIn('accessibilityLabel("轉錄進度")', pane)
        self.assertIn('估計還要約 \\(minutes) 分鐘', source)
        self.assertIn('TranscriptionProgressPane(state: desk.transcription)', source)
        self.assertIn('private struct DeskGroupCard<Content: View>', source)
        self.assertLess(source.index('private struct DeskGroupCard<Content: View>'), source.index('private struct TranscriptionProgressPane:'))
        self.assertIn('tests/desktop_transcription_progress.swift', runner)
        self.assertGreater(progress_at, notes_at)
        self.assertNotIn('TimelineView(.animation', source)

    def test_windows_window_failure_uses_browser(self):
        calls = []
        class FakeServer:
            url = 'http://127.0.0.1:7777/'
            def serve_forever(self):
                calls.append('serve')
            def shutdown(self):
                calls.append('shutdown')
            def server_close(self):
                calls.append('close')
            def cancel_processes(self):
                calls.append('cancel')
        webview = types.SimpleNamespace(create_window=lambda *a, **k: (_ for _ in ()).throw(RuntimeError('failed')))
        with patch.object(entry, 'is_windows', return_value=True), \
             patch.object(entry.webbrowser, 'open') as browser:
            entry._serve_app(FakeServer(), webview)
        browser.assert_called_once_with(FakeServer.url)
        self.assertIn('shutdown', calls)


if __name__ == '__main__':
    unittest.main()

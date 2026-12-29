"""Meeting Desk MCP adapter tests (SDK tests are optional)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.desktop.service import ACTION_REGISTRY, action_help, dispatch
from src.mcp_server.registry import (
    ALLOWED_ACTIONS, action_tool_specs, transcription_tool_specs, open_settings_tool_spec, schema_for_action, validate_arguments,
)
from src.mcp_server.server import _guide_result
from src.agent_connection import mark_mcp_seen, last_seen, recent_seen
from src.web_ui import ui_control


class MCPRegistryTests(unittest.TestCase):
    def test_notes_format_tools_are_available(self):
        specs = {item['name']: item for item in action_tool_specs()}
        for name in ('list_notes_formats', 'suggest_notes_format', 'normalize_notes_format_key',
                     'save_notes_format', 'delete_notes_format'):
            self.assertIn(name, specs)
        self.assertIn('notes_format', specs['handoff']['inputSchema']['properties'])
        self.assertTrue(specs['list_notes_formats']['annotations']['readOnlyHint'])

    def test_last_seen_uses_config_override_and_expires(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR':tmp}):
            repo = Path(tmp) / 'repo'
            mark_mcp_seen(repo)
            path = Path(tmp) / 'mcp-last-seen.json'
            self.assertEqual(set(json.loads(path.read_text())), {'at'})
            self.assertIsNotNone(last_seen(repo))
            path.write_text(json.dumps({'at':'2020-01-01T00:00:00+00:00'}))
            self.assertEqual(last_seen(repo), '2020-01-01T00:00:00+00:00')
            self.assertFalse(recent_seen(repo))

    def test_open_settings_is_read_only_and_section_is_restricted(self):
        spec = open_settings_tool_spec()
        self.assertEqual(spec['name'], 'open_settings')
        self.assertTrue(spec['annotations']['readOnlyHint'])
        self.assertFalse(spec['annotations']['destructiveHint'])
        validate_arguments(spec['inputSchema'], {})
        validate_arguments(spec['inputSchema'], {'section':'gpu'})
        with self.assertRaisesRegex(ValueError, 'gpu'):
            validate_arguments(spec['inputSchema'], {'section':'download'})
        self.assertNotIn('open_settings', ALLOWED_ACTIONS)

    def test_stale_ui_session_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'WHISPER_SCRIPT_DATA_DIR':tmp}):
            ui_control.write_session(8765, 'dummy')
            path = Path(tmp) / 'ui-session.json'
            self.assertTrue(path.is_file())
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with patch.object(ui_control.os, 'kill', side_effect=ProcessLookupError):
                self.assertIsNone(ui_control.read_session())
            ui_control.clear_session(8765, 'dummy')
            self.assertFalse(path.exists())

    def test_windows_pid_check_does_not_use_os_kill(self):
        with patch.object(ui_control, 'is_windows', return_value=True), \
             patch.object(ui_control.ctypes, 'windll', create=True) as windll:
            windll.kernel32.OpenProcess.return_value = 0
            self.assertFalse(ui_control._pid_exists(4242))
            windll.kernel32.OpenProcess.return_value = 77
            self.assertTrue(ui_control._pid_exists(4242))
            windll.kernel32.CloseHandle.assert_called_once_with(77)

    def test_open_settings_forwards_to_session_without_launching(self):
        with patch.object(ui_control, 'is_windows', return_value=True), \
             patch.object(ui_control, 'is_macos', return_value=False), \
             patch.object(ui_control, 'detect_nvidia', return_value=True), \
             patch.object(ui_control, 'package_status', return_value='未下載'), \
             patch.object(ui_control, 'read_session', return_value={'port':8765, 'token':'dummy', 'pid':1}), \
             patch.object(ui_control, 'send_reveal', return_value={'ok':True, 'opened':True}) as send, \
             patch.object(ui_control, 'launch_app') as launch:
            self.assertTrue(ui_control.open_settings()['opened'])
        send.assert_called_once()
        launch.assert_not_called()

    def test_open_settings_gpu_skips_without_nvidia_or_when_installed(self):
        cases = [
            (False, '未下載', 'no_nvidia', 'small', '沒有 NVIDIA'),
            (True, '已安裝', 'already_installed', 'medium', '直接開始轉錄'),
        ]
        for detected, status, reason, model, message in cases:
            with self.subTest(reason=reason), \
                 patch.object(ui_control, 'is_windows', return_value=True), \
                 patch.object(ui_control, 'is_macos', return_value=False), \
                 patch.object(ui_control, 'detect_nvidia', return_value=detected), \
                 patch.object(ui_control, 'package_status', return_value=status), \
                 patch.object(ui_control, 'read_session') as session, \
                 patch.object(ui_control, 'send_reveal') as send, \
                 patch.object(ui_control, 'write_pending') as pending, \
                 patch.object(ui_control, 'launch_app') as launch:
                result = ui_control.open_settings('gpu')
            self.assertTrue(result['ok'])
            self.assertTrue(result['skipped'])
            self.assertEqual(result['reason'], reason)
            self.assertEqual(result['section'], 'gpu')
            self.assertFalse(result['opened'])
            self.assertFalse(result['focused'])
            self.assertEqual(result['recommended_model'], model)
            self.assertEqual(result['gpu']['detected'], detected)
            self.assertEqual(result['gpu']['package_status'], status)
            self.assertIn(message, result['message'])
            self.assertIn('直接開始轉錄', result['next_step'])
            session.assert_not_called()
            send.assert_not_called()
            pending.assert_not_called()
            launch.assert_not_called()

    def test_open_settings_windows_gpu_skip_does_not_depend_on_host_os(self):
        with patch.object(ui_control, 'is_windows', return_value=True), \
             patch.object(ui_control, 'is_macos', return_value=True), \
             patch.object(ui_control, 'detect_nvidia', return_value=False), \
             patch.object(ui_control, 'package_status', return_value='未下載'), \
             patch.object(ui_control, 'read_session') as session, \
             patch.object(ui_control, 'launch_app') as launch:
            result = ui_control.open_settings('gpu')
        self.assertEqual(result['reason'], 'no_nvidia')
        self.assertTrue(result['skipped'])
        self.assertNotIn('Metal', result['message'])
        session.assert_not_called()
        launch.assert_not_called()

    def test_open_settings_gpu_skips_on_mac_with_medium(self):
        with patch.object(ui_control, 'is_windows', return_value=False), \
             patch.object(ui_control, 'is_macos', return_value=True), \
             patch.object(ui_control, 'detect_nvidia', return_value=False), \
             patch.object(ui_control, 'package_status', return_value='未下載'), \
             patch.object(ui_control, 'read_session') as session, \
             patch.object(ui_control, 'send_reveal') as send, \
             patch.object(ui_control, 'write_pending') as pending, \
             patch.object(ui_control, 'launch_app') as launch:
            result = ui_control.open_settings('gpu')
        self.assertEqual(result['reason'], 'macos_metal')
        self.assertTrue(result['skipped'])
        self.assertEqual(result['recommended_model'], 'medium')
        self.assertIn('Metal', result['message'])
        session.assert_not_called()
        send.assert_not_called()
        pending.assert_not_called()
        launch.assert_not_called()

    def test_open_settings_gpu_skips_on_linux_with_cpu_reason(self):
        with patch.object(ui_control, 'is_windows', return_value=False), \
             patch.object(ui_control, 'is_macos', return_value=False), \
             patch.object(ui_control, 'detect_nvidia', return_value=False), \
             patch.object(ui_control, 'package_status', return_value='未下載'), \
             patch.object(ui_control, 'read_session') as session, \
             patch.object(ui_control, 'send_reveal') as send, \
             patch.object(ui_control, 'write_pending') as pending, \
             patch.object(ui_control, 'launch_app') as launch:
            result = ui_control.open_settings('gpu')
        self.assertEqual(result['reason'], 'linux_cpu')
        self.assertTrue(result['skipped'])
        self.assertEqual(result['recommended_model'], 'medium')
        self.assertIn('Linux', result['message'])
        self.assertIn('CPU', result['message'])
        self.assertNotIn('Metal', result['message'])
        self.assertNotIn('Mac', result['message'])
        session.assert_not_called()
        send.assert_not_called()
        pending.assert_not_called()
        launch.assert_not_called()

    def test_open_settings_keeps_pending_request_when_launch_fails(self):
        with patch.object(ui_control, 'read_session', return_value=None), \
             patch.object(ui_control, 'write_pending') as pending, \
             patch.object(ui_control, 'launch_app', side_effect=OSError('unavailable')):
            result = ui_control.open_settings('model')
        pending.assert_called_once_with('model')
        self.assertTrue(result['ok'])
        self.assertFalse(result['opened'])
        self.assertEqual(result['section'], 'model')

    def test_mac_packaged_session_can_be_found_from_development_mcp(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {}, clear=True), \
             patch.object(ui_control.sys, 'platform', 'darwin'), \
             patch.object(ui_control, 'is_frozen', return_value=False), \
             patch.object(ui_control, '_file', return_value=Path(tmp) / 'missing-session.json'), \
             patch.object(ui_control, '_packaged_mac_data', return_value=Path(tmp)):
            (Path(tmp) / 'ui-session.json').write_text(
                json.dumps({'port':8765, 'token':'dummy', 'pid':os.getpid()}), encoding='utf-8')
            self.assertEqual(ui_control.read_session()['token'], 'dummy')

    def test_guidance_adds_only_new_mcp_fields(self):
        original = {"settings": {"model": "medium"}, "checks": []}
        guided = _guide_result("help", original)
        self.assertEqual({key: value for key, value in guided.items() if key != "workflow_guide"}, original)
        self.assertIn("轉錄", guided["workflow_guide"])
        for name in ("handoff", "import_job", "import_cleaned", "import_notes"):
            self.assertEqual(set(_guide_result(name, original)) - set(original), {"next_step"})
        self.assertIs(_guide_result("environment", original), original)

    def test_allowlist_and_registry_metadata(self):
        specs = action_tool_specs()
        self.assertEqual([spec["name"] for spec in specs], [name for name in ALLOWED_ACTIONS])
        registry = {item["name"]: item for item in ACTION_REGISTRY}
        for spec in specs:
            action = registry[spec["name"]]
            self.assertEqual(spec["name"], action["name"])
            self.assertTrue(spec["description"].startswith(action["summary"]))
            self.assertEqual(spec["inputSchema"], schema_for_action(action))
        for name in {"review", "settings", "rename", "save_edit", "import", "process", "inspect",
                     "prompts_info", "export_prompts", "import_prompts", "create_prompt_template", "open_prompts_dir"}:
            self.assertNotIn(name, [spec["name"] for spec in specs])

    def test_environment_description_and_returns(self):
        spec = {item['name']: item for item in action_tool_specs()}['environment']
        for phrase in ('先呼叫', 'NVIDIA', 'medium', 'small', 'Metal', 'gpu.package_status', 'auto_threads'):
            self.assertIn(phrase, spec['description'])
        self.assertIn('recommended_model', spec['action']['returns'])
        self.assertIn('advice', spec['action']['returns'])
        settings = next(item for item in ACTION_REGISTRY if item['name'] == 'settings')
        self.assertIn('gpu', settings['returns'])

    def test_schema_types_defaults_and_annotations(self):
        specs = {spec["name"]: spec for spec in action_tool_specs()}
        jobs = specs["list_jobs"]["inputSchema"]
        self.assertEqual(jobs["properties"]["include_archive"], {"type": "boolean", "default": False})
        self.assertEqual(jobs["properties"]["status"]["anyOf"], [
            {"type": "string"}, {"type": "array", "items": {"type": "string"}}
        ])
        self.assertEqual(jobs["required"], [])
        self.assertTrue(specs["list"]["annotations"]["readOnlyHint"])
        self.assertFalse(specs["handoff"]["annotations"]["readOnlyHint"])
        self.assertFalse(specs["handoff"]["annotations"]["destructiveHint"])
        self.assertTrue(specs["import_cleaned"]["annotations"]["destructiveHint"])
        self.assertIn("唯讀", specs["help"]["description"])
        self.assertIn("寫入", specs["handoff"]["description"])

    def test_new_registry_action_is_not_implicitly_opened(self):
        extra = {"name": "future", "summary": "未來 action", "required": {}, "optional": {},
                 "returns": [], "read_only": True, "long_running": False,
                 "cancellable": False, "handler": "future"}
        self.assertNotIn("future", [item["name"] for item in action_tool_specs([*ACTION_REGISTRY, extra])])

    def test_schema_validation_rejects_unknown_missing_and_wrong_types(self):
        schema = {spec["name"]: spec for spec in action_tool_specs()}["list_jobs"]["inputSchema"]
        with self.assertRaises(ValueError):
            validate_arguments(schema, {"bogus": True})
        with self.assertRaises(ValueError):
            validate_arguments(schema, {"include_archive": "yes"})

        required = {spec["name"]: spec for spec in action_tool_specs()}["handoff"]["inputSchema"]
        validate_arguments(required, {"folder": "/tmp/meeting"})
        self.assertEqual(required["required"], ["folder"])
        with self.assertRaises(ValueError):
            validate_arguments(required, {"folder": 123, "profile": "test"})
        with self.assertRaises(ValueError):
            validate_arguments(required, ["/tmp/meeting", "test"])

    def test_schema_validation_rejects_action_argument(self):
        schema = {spec["name"]: spec for spec in action_tool_specs()}["help"]["inputSchema"]
        with self.assertRaises(ValueError):
            validate_arguments(schema, {"action": "settings"})

    def test_cli_help_remains_complete(self):
        expected = [action["name"] for action in ACTION_REGISTRY]
        self.assertEqual(len(expected), 33)
        self.assertEqual([action["name"] for action in action_help()["actions"]], expected)
        self.assertEqual(
            [action["name"] for action in dispatch(object(), {"action": "help"})["actions"]],
            expected,
        )
        for name in {"review", "settings", "rename", "save_edit", "import", "process", "inspect",
                     "prompts_info", "export_prompts", "import_prompts", "create_prompt_template", "open_prompts_dir"}:
            self.assertIn(name, expected)


class MCPSDKTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        try:
            from mcp.client import ClientSession
            from mcp.client._memory import InMemoryTransport
        except ModuleNotFoundError:
            self.skipTest("未安裝 mcp SDK")
        self.ClientSession = ClientSession
        self.InMemoryTransport = InMemoryTransport
        self.temp = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self._cleanup)
        self.root = Path(self.temp.name) / "meetings"
        self.config = Path(self.temp.name) / "config"
        self.notes = Path(self.temp.name) / "notes"
        self.root.mkdir()
        self.config.mkdir()
        self.notes.mkdir()
        (self.notes / "test.md").write_text("---\nkey: test\ntitle: 測試\n---\n詞彙", encoding="utf-8")
        self.env = {"MEETING_RECORDS_DIR": str(self.root), "WHISPER_SCRIPT_CONFIG_DIR": str(self.config),
                    "PROMPT_NOTES_DIR": str(self.notes)}
        self.old_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        (self.config / "desktop_settings.json").write_text(
            json.dumps({"output_root": str(self.root), "whisper_root": str(Path(self.temp.name) / "whisper")}),
            encoding="utf-8",
        )

    async def _cleanup(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    async def _session(self, elicitation_callback=None):
        from src.mcp_server.server import create_server
        transport = self.InMemoryTransport(create_server())
        streams = await transport.__aenter__()
        session = self.ClientSession(*streams, elicitation_callback=elicitation_callback)
        await session.__aenter__()
        await session.initialize()
        return transport, session

    async def test_initialize_list_and_calls(self):
        transport, session = await self._session()
        try:
            listed = await session.list_tools()
            names = [tool.name for tool in listed.tools]
            self.assertEqual(names, list(ALLOWED_ACTIONS) + [spec["name"] for spec in transcription_tool_specs()] + ['open_settings'])
            help_result = await session.call_tool("help", {})
            self.assertFalse(help_result.is_error)
            self.assertEqual([tool["name"] for tool in help_result.structured_content["mcp_transcription_tools"]],
                             ["transcribe_start", "transcribe_status", "transcribe_cancel"])
            self.assertEqual([tool["name"] for tool in help_result.structured_content["mcp_ui_tools"]], ['open_settings'])
            self.assertEqual(
                [action["name"] for action in help_result.structured_content["actions"]],
                [action["name"] for action in ACTION_REGISTRY if action["name"] in ALLOWED_ACTIONS],
            )
            for name in {"review", "settings", "rename", "save_edit", "import", "process", "inspect",
                         "prompts_info", "export_prompts", "import_prompts", "create_prompt_template", "open_prompts_dir"}:
                self.assertNotIn(name, [
                    action["name"] for action in help_result.structured_content["actions"]
                ])
            jobs = await session.call_tool("list_jobs", {})
            self.assertFalse(jobs.is_error)
            self.assertEqual(jobs.structured_content["jobs"], [])
            self.assertIsNotNone(last_seen(Path(self.temp.name)))
            self.assertEqual(set(json.loads((self.config / 'mcp-last-seen.json').read_text())), {'at'})
            invalid_path = await session.call_tool("transcribe_start", {"path": "file:///tmp/audio.wav"})
            self.assertTrue(invalid_path.is_error)
            self.assertIn("next_step", invalid_path.structured_content)
            self.assertIn("拷貝為路徑名稱", invalid_path.structured_content["next_step"])
        finally:
            await session.__aexit__(None, None, None)
            await transport.__aexit__(None, None, None)

    async def test_help_rejects_unexposed_action_names(self):
        transport, session = await self._session()
        try:
            with patch("src.mcp_server.server.dispatch") as dispatch_mock:
                for name in ("review", "settings"):
                    result = await session.call_tool("help", {"name": name})
                    self.assertTrue(result.is_error, name)
                dispatch_mock.assert_not_called()

            result = await session.call_tool("help", {"name": "list_jobs"})
            self.assertFalse(result.is_error, result.content[0].text)
            self.assertEqual(result.structured_content["name"], "list_jobs")
        finally:
            await session.__aexit__(None, None, None)
            await transport.__aexit__(None, None, None)

    async def test_new_transcription_tools_in_memory(self):
        from src.mcp_server.transcription import TranscriptionManager
        transport, session = await self._session()
        meeting = {'id': str(self.root / 'example'), 'title': '示範會議'}
        with patch.object(TranscriptionManager, 'start', return_value={
            'job_id': 'job', 'meeting': meeting, 'status': 'running', 'next_step': '請查進度。'}), \
             patch.object(TranscriptionManager, 'status', return_value={
                 'job_id': 'job', 'meeting': meeting, 'status': 'running', 'stage': 'transcribe',
                 'error': None, 'progress_events': [{'stage': 'transcribe', 'status': 'started'}],
                 'handoff': None}), \
             patch.object(TranscriptionManager, 'cancel', return_value={
                 'job_id': 'job', 'status': 'cancelling', 'next_step': '請查狀態。'}):
            try:
                start = await session.call_tool('transcribe_start', {'path': str(self.root / 'audio.wav')})
                self.assertFalse(start.is_error, start.content[0].text)
                self.assertIn('next_step', start.structured_content)
                status = await session.call_tool('transcribe_status', {'job_id': 'job'})
                self.assertFalse(status.is_error, status.content[0].text)
                self.assertTrue(status.structured_content['progress_events'])
                self.assertIn('next_step', status.structured_content)
                cancelled = await session.call_tool('transcribe_cancel', {'job_id': 'job'})
                self.assertFalse(cancelled.is_error, cancelled.content[0].text)
                self.assertIn('next_step', cancelled.structured_content)
            finally:
                await session.__aexit__(None, None, None)
                await transport.__aexit__(None, None, None)

    async def test_elicitation_accept_in_memory_creates_handoff_once(self):
        import mcp_types as types
        from src.mcp_server.transcription import TranscriptionManager
        asked = []
        async def answer(context, params):
            asked.append(params.message)
            return types.ElicitResult(action='accept', content={'profile': 'test'})
        transport, session = await self._session(answer)
        meeting = {'id': str(self.root / 'example'), 'title': '示範會議'}
        status = {'job_id': 'job', 'meeting': meeting, 'status': 'completed',
                  'stage': 'completed', 'error': None, 'progress_events': [], 'handoff': None}
        with patch.object(TranscriptionManager, 'status', return_value=status), \
             patch.object(TranscriptionManager, 'claim_completion', side_effect=[True, False]), \
             patch.object(TranscriptionManager, 'set_handoff') as saved, \
             patch('src.mcp_server.server.dispatch', return_value={'job_id': 'clean-job'}) as dispatched:
            try:
                first = await session.call_tool('transcribe_status', {'job_id': 'job'})
                self.assertFalse(first.is_error, first.content[0].text)
                self.assertEqual(first.structured_content['handoff']['job_id'], 'clean-job')
                second = await session.call_tool('transcribe_status', {'job_id': 'job'})
                self.assertFalse(second.is_error, second.content[0].text)
                self.assertEqual(len(asked), 1)
                saved.assert_called_once()
                dispatched.assert_called_once()
            finally:
                await session.__aexit__(None, None, None)
                await transport.__aexit__(None, None, None)

    async def test_handoff_round_trip_in_temp_root(self):
        folder = self.root / "2026-11-26_0900_demo"
        folder.mkdir()
        raw = folder / "demo_transcription.txt"
        prepared = folder / "demo_transcription_prepared.txt"
        srt = folder / "demo_transcription.srt"
        raw.write_text("這是一段會議逐字稿。", encoding="utf-8")
        prepared.write_text(raw.read_text(encoding="utf-8"), encoding="utf-8")
        digest = hashlib.sha256(raw.read_bytes()).hexdigest()
        (prepared.with_suffix(".txt.manifest.json")).write_text(json.dumps({
            "source_sha256": digest,
            "output_sha256": hashlib.sha256(prepared.read_bytes()).hexdigest(),
        }), encoding="utf-8")
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n這是一段會議逐字稿。\n", encoding="utf-8")
        (folder / "source_meta.json").write_text(json.dumps({"safe_stem": "demo"}), encoding="utf-8")
        (folder / "desktop_state.json").write_text(json.dumps({"title": "示範會議", "attempts": []}), encoding="utf-8")
        transport, session = await self._session()
        try:
            result = await session.call_tool("handoff", {"folder": str(folder), "profile": "test"})
            self.assertFalse(result.is_error, result.content[0].text)
            self.assertTrue(Path(result.structured_content["path"]).is_file())
            self.assertIn(result.structured_content["job_id"], result.structured_content["agent_instruction"])
            self.assertIn(result.structured_content["path"], result.structured_content["agent_instruction"])
        finally:
            await session.__aexit__(None, None, None)
            await transport.__aexit__(None, None, None)

    async def test_allowlist_and_arguments_are_enforced_before_dispatch(self):
        before = (self.config / "desktop_settings.json").read_text(encoding="utf-8")
        transport, session = await self._session()
        try:
            rejected = ["settings", "review", "rename", "save_edit", "import", "process", "inspect"]
            with patch("src.mcp_server.server.dispatch") as dispatch_mock, \
                    patch("src.mcp_server.server.DesktopService") as service_mock:
                for name in rejected:
                    result = await session.call_tool(name, {"settings": {}} if name == "settings" else {})
                    self.assertTrue(result.is_error, name)
                self.assertFalse(dispatch_mock.called)
                self.assertFalse(service_mock.called)
            self.assertEqual(before, (self.config / "desktop_settings.json").read_text(encoding="utf-8"))

            with patch("src.mcp_server.server.dispatch") as dispatch_mock:
                result = await session.call_tool("help", {"action": "settings", "settings": {}})
                self.assertTrue(result.is_error)
                dispatch_mock.assert_not_called()
                result = await session.call_tool("list_jobs", {"bogus": True})
                self.assertTrue(result.is_error)
                dispatch_mock.assert_not_called()
        finally:
            await session.__aexit__(None, None, None)
            await transport.__aexit__(None, None, None)


class MCPMissingSDKMessageTests(unittest.TestCase):
    def test_cli_has_clear_message_without_sdk(self):
        # This test is only meaningful under a Python interpreter without mcp.
        if any(Path(path, "mcp").is_dir() for path in sys.path if path):
            self.skipTest("目前 Python 環境有 mcp")
        result = subprocess.run([sys.executable, "-m", "src.mcp_server"], input="", text=True,
                                capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mcp SDK", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

"""MCP 轉錄包裝測試；不使用正式會議資料或真正 Whisper。"""
import asyncio
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.desktop.service import DesktopService
from src.mcp_server.registry import transcription_tool_specs, validate_arguments
from src.mcp_server.server import _completed_status, _failure_step, _guide_result, _serve_stdio, TRANSCRIPTION_HELP
from src.mcp_server.transcription import TranscriptionManager, local_audio_path, safe_error_summary
from src.transcription.types import Stage, TranscriptionError
from src.transcription.subprocess_runner import DefaultSubprocessRunner


class PathTests(unittest.TestCase):
    def test_restores_pasted_paths_only_when_original_does_not_exist(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            spaced = root / 'voice note.wav'
            spaced.write_bytes(b'audio')
            self.assertEqual(local_audio_path(str(spaced).replace(' ', r'\ ')), str(spaced.resolve()))
            self.assertEqual(local_audio_path(f'"{spaced}"'), str(spaced.resolve()))
            self.assertEqual(local_audio_path(f"'{spaced}'"), str(spaced.resolve()))
            backslash = root / r'voice\ note.wav'
            backslash.write_bytes(b'audio')
            self.assertEqual(local_audio_path(str(backslash)), str(backslash.resolve()))
            for value in (f'"{root}"', "'https://example.invalid/a.wav'", r'file\://tmp/a.wav'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    local_audio_path(value)

    def test_rejects_unsafe_paths_and_accepts_local_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            good = root / 'voice.wav'
            good.write_bytes(b'audio')
            self.assertEqual(local_audio_path(str(good)), str(good.resolve()))
            link = root / 'linked.wav'
            link.symlink_to(good)
            self.assertEqual(local_audio_path(str(link)), str(good.resolve()))
            bad = root / 'notes.txt'
            bad.write_text('text')
            for value in ('file:///tmp/a.wav', 'https://example.invalid/a.wav', str(root),
                          str(root / 'missing.wav'), str(bad), 'relative.wav', str(good) + '\n', str(good) + '\x85'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    local_audio_path(value)
            special = root / 'special.wav'
            import os
            os.mkfifo(special)
            with self.assertRaises(ValueError):
                local_audio_path(str(special))

    def test_valid_audio_imports_into_configured_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            audio = base / 'voice.wav'
            audio.write_bytes(b'audio')
            meetings = base / 'meetings'
            service = DesktopService(base, {'output_root': str(meetings)})
            with patch.object(service, 'inspect_audio', return_value={'path': local_audio_path(str(audio))}):
                result = service.import_audio(local_audio_path(str(audio)), '示範會議', '2026-12-01 10:00')
            self.assertTrue(Path(result['meeting']['id']).is_relative_to(meetings.resolve()))
            self.assertTrue(result['meeting']['id'])

    def test_tool_schemas_and_help(self):
        specs = {item['name']: item for item in transcription_tool_specs()}
        self.assertEqual(set(specs), {'transcribe_start', 'transcribe_status', 'transcribe_cancel'})
        self.assertEqual(len(TRANSCRIPTION_HELP), 3)
        self.assertIn('估計剩餘時間', specs['transcribe_status']['description'])
        self.assertIn('GPU 失敗，已改用 CPU 完成', specs['transcribe_status']['description'])
        self.assertIn('不帶就用 Meeting Desk 目前設定', specs['transcribe_start']['description'])
        self.assertNotIn('default', specs['transcribe_start']['inputSchema']['properties']['language'])
        validate_arguments(specs['transcribe_start']['inputSchema'], {'path': '/tmp/a.wav'})
        validate_arguments(specs['transcribe_start']['inputSchema'], {'path': '/tmp/a.wav', 'language': 'zh'})
        with self.assertRaises(ValueError):
            validate_arguments(specs['transcribe_start']['inputSchema'], {'path': '/tmp/a.wav', 'language': 'invalid'})
        for seconds in (-1, 26, True, '2'):
            with self.assertRaises(ValueError):
                validate_arguments(specs['transcribe_status']['inputSchema'],
                                   {'job_id': 'job', 'wait_seconds': seconds})
        original = {'actions': []}
        self.assertEqual({key: value for key, value in _guide_result('help', original).items()
                          if key != 'workflow_guide'}, original)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.audio = self.root / 'voice.wav'
        self.audio.write_bytes(b'audio')
        self.folder = self.root / 'meetings' / 'meeting'
        self.folder.mkdir(parents=True)
        self.manager = TranscriptionManager()
        self.addCleanup(self.manager.close)
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.worker_languages = []

    def fake_dispatch(self, service, request, cancellation=None, progress=None):
        self.calls.append(request['action'])
        if request['action'] == 'inspect':
            return {'title': '會議', 'meeting_time': '2026-12-01 10:00'}
        if request['action'] == 'import':
            return {'meeting': {'id': str(self.folder), 'title': request['title']}}
        if request['action'] == 'process':
            self.worker_languages.append(service.settings['language'])
            progress({'stage': 'transcribe', 'status': 'started'})
            self.started.set()
            self.release.wait(2)
            cancellation.throw_if_cancelled('transcribe')
            return {'meeting': {'id': str(self.folder), 'title': '會議', 'prepared': True},
                    'backend': 'GPU 失敗，已改用 CPU 完成',
                    'files': {'raw': str(self.folder / 'example_transcription.txt'),
                              'srt': str(self.folder / 'example_transcription.srt')}}
        if request['action'] == 'handoff':
            return {'job_id': 'clean-job', 'path': str(self.folder / 'job.json')}
        raise AssertionError(request)

    def test_start_progress_single_active_and_completion(self):
        with patch('src.mcp_server.transcription.DesktopService') as service_type, \
             patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
            service_type.return_value.settings = {'model': 'small', 'language': 'auto'}
            before = time.monotonic()
            start = self.manager.start(str(self.audio))
            self.assertLess(time.monotonic() - before, 1)
            self.assertEqual(start['meeting']['id'], str(self.folder))
            self.assertTrue(self.started.wait(1))
            with self.assertRaisesRegex(ValueError, '已有一個'):
                self.manager.start(str(self.audio))
            status = self.manager.status(start['job_id'])
            self.assertEqual(status['stage'], 'transcribe')
            self.assertTrue(status['progress_events'])
            self.release.set()
            self.manager._jobs[start['job_id']]['thread'].join(2)
            completed = self.manager.status(start['job_id'])
            self.assertEqual(completed['language'], 'auto')
            self.assertEqual(completed['status'], 'completed')
            self.assertEqual(completed['backend'], 'GPU 失敗，已改用 CPU 完成')
            self.assertTrue(completed['files']['raw'].endswith('_transcription.txt'))
            self.assertEqual(self.calls[:3], ['inspect', 'import', 'process'])

    def test_omitted_language_uses_current_setting_for_worker_and_status(self):
        for configured_language in ('zh', 'auto'):
            with self.subTest(language=configured_language), \
                 patch('src.mcp_server.transcription.DesktopService') as service_type, \
                 patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
                service_type.return_value.settings = {'model': 'small', 'language': configured_language}
                started = self.manager.start(str(self.audio))
                job_id = started['job_id']
                self.assertEqual(self.manager._jobs[job_id]['language'], configured_language)
                self.assertEqual(self.manager.status(job_id)['language'], configured_language)
                self.release.set()
                self.manager._jobs[job_id]['thread'].join(2)
                self.assertEqual(self.worker_languages[-1], configured_language)
                self.assertEqual(self.manager.status(job_id)['language'], configured_language)
                service_type.return_value.save_settings.assert_not_called()
                self.release.clear()

    def test_explicit_language_is_used_for_worker_and_status(self):
        with patch('src.mcp_server.transcription.DesktopService') as service_type, \
             patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
            service_type.return_value.settings = {'model': 'small', 'language': 'auto'}
            started = self.manager.start(str(self.audio), language='zh')
            self.assertEqual(service_type.return_value.settings['language'], 'zh')
            self.assertEqual(self.manager._jobs[started['job_id']]['language'], 'zh')
            self.assertEqual(self.manager.status(started['job_id'])['language'], 'zh')
            self.release.set()
            self.manager._jobs[started['job_id']]['thread'].join(2)
            self.assertEqual(self.worker_languages, ['zh'])
            self.assertEqual(self.manager.status(started['job_id'])['language'], 'zh')
            service_type.return_value.save_settings.assert_not_called()

    def test_invalid_language_is_rejected_before_service_starts(self):
        with patch('src.mcp_server.transcription.DesktopService') as service_type:
            with self.assertRaisesRegex(ValueError, '轉錄語言不支援'):
                self.manager.start(str(self.audio), language='invalid')
            service_type.assert_not_called()

    def test_cancel_and_shutdown_stop_worker(self):
        with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
            start = self.manager.start(str(self.audio))
            self.assertTrue(self.started.wait(1))
            self.assertEqual(self.manager.cancel(start['job_id'])['status'], 'cancelling')
            self.release.set()
            self.manager._jobs[start['job_id']]['thread'].join(2)
            self.assertEqual(self.manager.status(start['job_id'])['status'], 'cancelled')
            self.release.clear()
            self.started.clear()
            second = self.manager.start(str(self.audio))
            self.assertTrue(self.started.wait(1))
            self.release.set()
            self.manager.close()
            self.assertEqual(self.manager.status(second['job_id'])['status'], 'cancelled')

    def test_failed_status_includes_bounded_safe_diagnostic(self):
        def failing_dispatch(service, request, cancellation=None, progress=None):
            if request['action'] != 'process':
                return self.fake_dispatch(service, request, cancellation, progress)
            raise TranscriptionError(Stage.NORMALIZE, 'FFmpeg normalization failed',
                                     diagnostic='banner\nInvalid data found when processing input\x1b\n')
        with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', failing_dispatch):
            started = self.manager.start(str(self.audio))
            self.manager._jobs[started['job_id']]['thread'].join(2)
        status = self.manager.status(started['job_id'])
        self.assertEqual(status['status'], 'failed')
        self.assertIn('請檢查音檔', status['error'])
        self.assertEqual(status['error_summary'], 'Invalid data found when processing input')
        self.assertIn(status['error_summary'], _failure_step(status))
        self.assertLessEqual(len(safe_error_summary(RuntimeError('x' * 500))), 300)
        self.assertNotIn('secret', safe_error_summary(RuntimeError('TOKEN=secret --command /Users/user/audio.wav')))

    def test_close_has_shared_join_deadline(self):
        worker = Mock()
        worker.join.side_effect = lambda timeout: time.sleep(0.02)
        controller = Mock()
        self.manager._jobs['hung'] = {'status': 'running', 'controller': controller, 'thread': worker}
        self.manager.close()
        controller.cancel.assert_called_once()
        self.assertGreaterEqual(worker.join.call_args.args[0], 0)
        self.assertLessEqual(worker.join.call_args.args[0], 5)

    def test_close_reaps_running_child_process(self):
        children = []
        def create_process(**kwargs):
            child = subprocess.Popen(**kwargs)
            children.append(child)
            self.started.set()
            return child
        runner = DefaultSubprocessRunner(process_factory=create_process)
        def subprocess_dispatch(service, request, cancellation=None, progress=None):
            if request['action'] != 'process':
                return self.fake_dispatch(service, request, cancellation, progress)
            runner.run([sys.executable, '-c', 'import time; time.sleep(30)'], cancellation=cancellation)
            raise AssertionError('cancelled process unexpectedly completed')
        try:
            with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', subprocess_dispatch):
                started = self.manager.start(str(self.audio))
                self.assertTrue(self.started.wait(2))
                before = time.monotonic()
                self.manager.close()
                self.assertLess(time.monotonic() - before, 5.5)
                self.assertEqual(self.manager.status(started['job_id'])['status'], 'cancelled')
                self.assertIsNotNone(children[0].poll())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=2)


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_end_closes_running_manager(self):
        class FakeServer:
            def __init__(self):
                self.transcription_manager = SimpleNamespace(close=Mock())
            def create_initialization_options(self):
                return None
            async def run(self, read, write, options):
                raise RuntimeError('連線結束')
        server = FakeServer()
        with self.assertRaises(RuntimeError):
            await _serve_stdio(server, None, None)
        server.transcription_manager.close.assert_called_once()


class ElicitationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = TranscriptionManager()
        self.job_id = 'test-job'
        self.manager._jobs[self.job_id] = {'status': 'completed', 'asked': False, 'handoff': None}
        self.meeting = {'id': '/tmp/fake-meeting'}
        self.profiles = [{'key': 'example', 'label': '示範提示詞', 'available': True}]
        self.calls = []

    async def check(self, action, supported=True, profiles=None):
        selected = self.profiles if profiles is None else profiles
        session = SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True) if supported else None)
        async def elicit(message, schema):
            self.calls.append('elicit')
            return SimpleNamespace(action=action, content={'profile': 'example'} if action == 'accept' else None)
        session.elicit = elicit
        context = SimpleNamespace(session=session)
        def dispatch(service, request):
            self.calls.append('handoff')
            return {'job_id': 'clean-job'}
        with patch('src.mcp_server.server.DesktopService') as service, patch('src.mcp_server.server.dispatch', dispatch):
            service.return_value.environment.return_value = {'profiles': selected}
            result = await _completed_status(self.manager, self.job_id, context,
                                             {'meeting': self.meeting, 'status': 'completed'})
            again = await _completed_status(self.manager, self.job_id, context,
                                            {'meeting': self.meeting, 'status': 'completed'})
        self.assertIn('next_step', result)
        self.assertIn('next_step', again)
        self.assertLessEqual(self.calls.count('elicit'), 1)
        return result

    async def test_accept_creates_handoff_once(self):
        result = await self.check('accept')
        self.assertEqual(self.calls, ['elicit', 'handoff'])
        self.assertIn('handoff', result)

    async def test_completed_status_exposes_transcription_warning(self):
        warning = {'code': 'repetition', 'message': '逐字稿後段可能遺失。'}
        meeting = {**self.meeting, 'warnings': [warning]}
        session = SimpleNamespace(client_capabilities=None)
        with patch('src.mcp_server.server.DesktopService') as service:
            service.return_value.environment.return_value = {'profiles': []}
            result = await _completed_status(self.manager, self.job_id,
                                             SimpleNamespace(session=session),
                                             {'meeting': meeting, 'status': 'completed'})
        self.assertEqual(result['warnings'], [warning])
        self.assertIn(warning['message'], result['next_step'])

    async def test_elicitation_message_shows_title_and_key(self):
        session = SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True))
        seen = []
        async def elicit(message, schema):
            seen.append((message, schema))
            return SimpleNamespace(action='decline', content=None)
        session.elicit = elicit
        with patch('src.mcp_server.server.DesktopService') as service:
            service.return_value.environment.return_value = {'profiles': self.profiles}
            await _completed_status(self.manager, self.job_id, SimpleNamespace(session=session),
                                    {'meeting': self.meeting, 'status': 'completed'})
        self.assertIn('示範提示詞（example）', seen[0][0])
        self.assertEqual(seen[0][1]['properties']['profile']['enum'], ['example'])

    async def test_accepted_handoff_failure_keeps_retry_guidance(self):
        session = SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True))
        asked = []
        async def elicit(message, schema):
            asked.append(message)
            return SimpleNamespace(action='accept', content={'profile': 'example'})
        session.elicit = elicit
        def failed_handoff(service, request):
            raise ValueError('原始逐字稿不存在')
        with patch('src.mcp_server.server.DesktopService') as service, patch('src.mcp_server.server.dispatch', failed_handoff):
            service.return_value.environment.return_value = {'profiles': self.profiles}
            first = await _completed_status(self.manager, self.job_id, SimpleNamespace(session=session),
                                            {'meeting': self.meeting, 'status': 'completed'})
            again = await _completed_status(self.manager, self.job_id, SimpleNamespace(session=session),
                                            {'meeting': self.meeting, 'status': 'completed',
                                             'handoff_error': self.manager._jobs[self.job_id]['handoff_error']})
        self.assertEqual(len(asked), 1)
        for result in (first, again):
            self.assertIn('使用者已選擇清洗，但建立交接失敗：原始逐字稿不存在', result['next_step'])
            self.assertIn('handoff 工具重試', result['next_step'])
            self.assertNotIn('要接著清洗嗎', result['next_step'])

    async def test_decline_falls_back(self):
        result = await self.check('decline')
        self.assertEqual(self.calls, ['elicit'])
        self.assertIn('要接著清洗嗎', result['next_step'])

    async def test_unsupported_falls_back(self):
        result = await self.check('accept', supported=False)
        self.assertEqual(self.calls, [])
        self.assertIn('要接著清洗嗎', result['next_step'])

    async def test_cancel_falls_back(self):
        result = await self.check('cancel')
        self.assertEqual(self.calls, ['elicit'])
        self.assertIn('要接著清洗嗎', result['next_step'])

    async def test_elicitation_error_falls_back(self):
        session = SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True))
        async def broken(message, schema):
            raise RuntimeError('無法顯示視窗')
        session.elicit = broken
        with patch('src.mcp_server.server.DesktopService') as service:
            service.return_value.environment.return_value = {'profiles': self.profiles}
            result = await _completed_status(self.manager, self.job_id,
                                             SimpleNamespace(session=session),
                                             {'meeting': self.meeting, 'status': 'completed'})
        self.assertIn('要接著清洗嗎', result['next_step'])

    async def test_builtin_only_offers_cleaning_and_elicitation(self):
        builtin = [{'key': 'builtin-proofread', 'label': '內建校字', 'available': True}]
        result = await self.check('decline', profiles=builtin)
        self.assertEqual(self.calls, ['elicit'])
        self.assertIn('可直接選內建校字清洗', result['next_step'])
        self.assertIn('直接使用 TXT／SRT', result['next_step'])

    async def test_builtin_only_accept_creates_handoff(self):
        builtin = [{'key': 'builtin-proofread', 'label': '內建校字', 'available': True}]
        session = SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True))
        async def elicit(_message, schema):
            self.assertEqual(schema['properties']['profile']['enum'], ['builtin-proofread'])
            return SimpleNamespace(action='accept', content={'profile': 'builtin-proofread'})
        session.elicit = elicit
        requests = []
        def dispatch(_service, request):
            requests.append(request)
            return {'job_id': 'clean-job'}
        with patch('src.mcp_server.server.DesktopService') as service, patch('src.mcp_server.server.dispatch', dispatch):
            service.return_value.environment.return_value = {'profiles': builtin}
            result = await _completed_status(self.manager, self.job_id, SimpleNamespace(session=session),
                                             {'meeting': self.meeting, 'status': 'completed'})
        self.assertEqual(requests[0]['profile'], 'builtin-proofread')
        self.assertIn('handoff', result)

    async def test_custom_profiles_still_offer_builtin(self):
        profiles = [{'key': 'builtin-proofread', 'label': '內建校字', 'available': True}, *self.profiles]
        result = await self.check('decline', profiles=profiles)
        self.assertIn('自訂提示詞可選 示範提示詞', result['next_step'])
        self.assertIn('也可選內建校字', result['next_step'])


if __name__ == '__main__':
    unittest.main()

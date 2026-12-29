"""MCP 轉錄包裝測試；不使用正式會議資料或真正 Whisper。"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.desktop.service import DesktopService, REPO
from src.mcp_server.registry import transcription_tool_specs, validate_arguments
from src.mcp_server.server import _completed_status, _failure_step, _guide_result, _serve_stdio, TRANSCRIPTION_HELP
from src.mcp_server.transcription import (
    TranscriptionManager, _initial_backend, _pid_alive, local_audio_path, run_transcription_job, safe_error_summary,
    spawn_detached, worker_command,
)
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
            renamed = base / 'renamed.wav'
            renamed.write_bytes(b'audio')
            with patch.object(service, 'inspect_audio', return_value={'path': local_audio_path(str(renamed))}):
                with self.assertRaisesRegex(ValueError, '已經匯入過了'):
                    service.import_audio(local_audio_path(str(renamed)), '改名會議', '2026-12-02 11:00')

    def test_tool_schemas_and_help(self):
        specs = {item['name']: item for item in transcription_tool_specs()}
        self.assertEqual(set(specs), {'transcribe_start', 'transcribe_status', 'transcribe_cancel'})
        self.assertEqual(len(TRANSCRIPTION_HELP), 3)
        self.assertIn('估計剩餘時間', specs['transcribe_status']['description'])
        self.assertIn('GPU 失敗，已改用 CPU 完成', specs['transcribe_status']['description'])
        self.assertIn('Linux（CPU）', specs['transcribe_status']['description'])
        self.assertIn('Mac（Metal）', specs['transcribe_status']['description'])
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
        environment = patch.dict('os.environ', {
            'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
            'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
            'MEETING_RECORDS_DIR': str(self.root / 'meetings'),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.threads = []

        def inline(job_path):
            thread = threading.Thread(target=run_transcription_job, args=(job_path,), daemon=True)
            thread.start()
            self.threads.append(thread)
            return os.getpid()

        self.manager = TranscriptionManager(jobs_dir=self.root / 'jobs', spawn=inline)
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.worker_languages = []
        self.addCleanup(self._stop_workers)

    def _stop_workers(self):
        self.release.set()
        for thread in self.threads:
            thread.join(2)
        self.manager.close()

    def join_worker(self):
        self.assertTrue(self.threads)
        self.threads[-1].join(2)
        self.assertFalse(self.threads[-1].is_alive())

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
            self.join_worker()
            completed = self.manager.status(start['job_id'])
            self.assertEqual(completed['language'], 'auto')
            self.assertEqual(completed['status'], 'completed')
            self.assertEqual(completed['backend'], 'GPU 失敗，已改用 CPU 完成')
            self.assertTrue(completed['files']['raw'].endswith('_transcription.txt'))
            self.assertEqual(self.calls[:3], ['inspect', 'import', 'process'])

    def test_completed_status_uses_latest_meeting_and_keeps_snapshot_on_read_failure(self):
        job = {'job_id': 'example', 'status': 'completed', 'stage': 'completed',
               'meeting': {'id': str(self.folder), 'status': '待 LLM 清洗'}}
        self.manager.jobs_dir.mkdir()
        (self.manager.jobs_dir / 'example.json').write_text(json.dumps(job), encoding='utf-8')
        latest = {'id': str(self.folder), 'status': '待檢查清洗稿',
                  'cleaned': True, 'title': '示範會議'}
        with patch('src.mcp_server.transcription.DesktopService') as service_type:
            service_type.return_value.meetings.return_value = {'meetings': [latest]}
            self.assertEqual(self.manager.status('example')['meeting'], latest)
            service_type.return_value.meetings.return_value = {'meetings': []}
            self.assertEqual(self.manager.status('example')['meeting'], job['meeting'])
            service_type.return_value.meetings.side_effect = OSError('unavailable')
            self.assertEqual(self.manager.status('example')['meeting'], job['meeting'])
        self.assertEqual(job['meeting']['status'], '待 LLM 清洗')

    def test_omitted_language_uses_current_setting_for_worker_and_status(self):
        for configured_language in ('zh', 'auto'):
            with self.subTest(language=configured_language), \
                 patch('src.mcp_server.transcription.DesktopService') as service_type, \
                 patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
                service_type.return_value.settings = {'model': 'small', 'language': configured_language}
                started = self.manager.start(str(self.audio))
                job_id = started['job_id']
                self.assertEqual(self.manager.status(job_id)['language'], configured_language)
                self.release.set()
                self.join_worker()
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
            self.assertEqual(self.manager.status(started['job_id'])['language'], 'zh')
            self.release.set()
            self.join_worker()
            self.assertEqual(self.worker_languages, ['zh'])
            self.assertEqual(self.manager.status(started['job_id'])['language'], 'zh')
            service_type.return_value.save_settings.assert_not_called()

    def test_invalid_language_is_rejected_before_service_starts(self):
        with patch('src.mcp_server.transcription.DesktopService') as service_type:
            with self.assertRaisesRegex(ValueError, '轉錄語言不支援'):
                self.manager.start(str(self.audio), language='invalid')
            service_type.assert_not_called()

    def test_explicit_cancel_stops_worker_but_close_does_not(self):
        with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
            start = self.manager.start(str(self.audio))
            self.assertTrue(self.started.wait(1))
            self.assertEqual(self.manager.cancel(start['job_id'])['status'], 'cancelling')
            self.release.set()
            self.join_worker()
            self.assertEqual(self.manager.status(start['job_id'])['status'], 'cancelled')
            self.release.clear()
            self.started.clear()
            second = self.manager.start(str(self.audio))
            self.assertTrue(self.started.wait(1))
            self.manager.close()
            self.assertEqual(self.manager.status(second['job_id'])['status'], 'running')
            self.assertIn('連線中斷不會取消', second['next_step'])
            self.release.set()
            self.join_worker()
            self.assertEqual(self.manager.status(second['job_id'])['status'], 'completed')

    def test_failed_status_includes_bounded_safe_diagnostic(self):
        def failing_dispatch(service, request, cancellation=None, progress=None):
            if request['action'] != 'process':
                return self.fake_dispatch(service, request, cancellation, progress)
            raise TranscriptionError(Stage.NORMALIZE, 'FFmpeg normalization failed',
                                     diagnostic='banner\nInvalid data found when processing input\x1b\n')
        with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', failing_dispatch):
            started = self.manager.start(str(self.audio))
            self.join_worker()
        status = self.manager.status(started['job_id'])
        self.assertEqual(status['status'], 'failed')
        self.assertIn('請檢查音檔', status['error'])
        self.assertEqual(status['error_summary'], 'Invalid data found when processing input')
        self.assertIn(status['error_summary'], _failure_step(status))
        self.assertLessEqual(len(safe_error_summary(RuntimeError('x' * 500))), 300)
        self.assertNotIn('secret', safe_error_summary(RuntimeError('TOKEN=secret --command /Users/user/audio.wav')))

    def test_close_does_not_cancel_or_join_background_work(self):
        with patch('src.mcp_server.transcription.DesktopService'), patch('src.mcp_server.transcription.dispatch', self.fake_dispatch):
            started = self.manager.start(str(self.audio))
            self.assertTrue(self.started.wait(1))
            before = time.monotonic()
            self.manager.close()
            self.assertLess(time.monotonic() - before, 0.5)
            self.assertEqual(self.manager.status(started['job_id'])['status'], 'running')
            other = TranscriptionManager(jobs_dir=self.manager.jobs_dir, spawn=lambda _path: os.getpid())
            self.assertEqual(other.status(started['job_id'])['status'], 'running')
            self.assertEqual(other.status(started['job_id'])['stage'], 'transcribe')
            self.release.set()
            self.join_worker()
            self.assertEqual(self.manager.status(started['job_id'])['status'], 'completed')

    def test_explicit_cancel_reaps_running_child_process(self):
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
                self.manager.close()
                self.assertIsNone(children[0].poll())
                self.assertEqual(self.manager.status(started['job_id'])['status'], 'running')
                self.assertEqual(self.manager.cancel(started['job_id'])['status'], 'cancelling')
                self.threads[-1].join(5)
                self.assertEqual(self.manager.status(started['job_id'])['status'], 'cancelled')
                self.assertIsNotNone(children[0].poll())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=2)


    def test_initial_backend_labels_follow_platform(self):
        with patch('src.mcp_server.transcription.is_windows', return_value=True), \
             patch('src.platform_support.is_macos', return_value=True), \
             patch('src.mcp_server.transcription.selected_backend', return_value='cpu'):
            self.assertEqual(_initial_backend({}), 'CPU')
        with patch('src.mcp_server.transcription.is_windows', return_value=True), \
             patch('src.platform_support.is_macos', return_value=True), \
             patch('src.mcp_server.transcription.selected_backend', return_value='gpu'):
            self.assertEqual(_initial_backend({}), 'GPU（NVIDIA CUDA）')
        with patch('src.mcp_server.transcription.is_windows', return_value=False), \
             patch('src.platform_support.is_windows', return_value=False), \
             patch('src.platform_support.is_macos', return_value=True):
            self.assertEqual(_initial_backend({}), 'Mac（Metal）')
        with patch('src.mcp_server.transcription.is_windows', return_value=False), \
             patch('src.platform_support.is_windows', return_value=False), \
             patch('src.platform_support.is_macos', return_value=False):
            self.assertEqual(_initial_backend({}), 'Linux（CPU）')

    def test_worker_command_and_detached_spawn_flags(self):
        job = self.root / 'queued.json'
        with patch('src.mcp_server.transcription.is_frozen', return_value=False):
            command = worker_command(job)
        self.assertEqual(command[1:], ['-m', 'src.mcp_server.transcription_worker', str(job)])
        with patch('src.mcp_server.transcription.is_frozen', return_value=True), \
             patch('src.mcp_server.transcription.sys.executable', '/tmp/MeetingDesk'):
            frozen = worker_command(job)
        self.assertEqual(frozen[1:], ['--mcp-transcribe-worker', str(job)])
        with patch('src.mcp_server.transcription.subprocess.Popen') as popen, \
             patch('src.mcp_server.transcription.is_windows', return_value=False), \
             patch('src.mcp_server.transcription.is_frozen', return_value=False):
            popen.return_value.pid = 321
            popen.return_value.wait.return_value = 0
            pid = spawn_detached(job, command=['/bin/echo', 'ok'])
        self.assertEqual(pid, 321)
        self.assertTrue(popen.call_args.kwargs['start_new_session'])
        self.assertTrue(popen.call_args.kwargs['close_fds'])
        self.assertIs(popen.call_args.kwargs['stdin'], subprocess.DEVNULL)
        with patch('src.mcp_server.transcription.subprocess.Popen') as popen, \
             patch('src.mcp_server.transcription.is_windows', return_value=True), \
             patch('src.mcp_server.transcription.is_frozen', return_value=False):
            popen.return_value.pid = 7
            popen.return_value.wait.return_value = 0
            spawn_detached(job, command=['/bin/echo', 'ok'])
        self.assertTrue(popen.call_args.kwargs['creationflags'] & 0x00000008)
        self.assertNotIn('start_new_session', popen.call_args.kwargs)

    def test_detached_worker_outlives_parent_and_new_session_can_cancel(self):
        jobs = self.root / 'detached-jobs'
        jobs.mkdir()
        job_id = 'detach-job'
        job_path = jobs / f'{job_id}.json'
        job_path.write_text(json.dumps({
            'job_id': job_id, 'meeting': {'id': str(self.folder), 'title': '示範'},
            'status': 'running', 'language': 'auto', 'stage': 'queued', 'progress_events': [],
            'error': None, 'error_summary': None, 'backend': 'Mac（Metal）', 'files': {},
            'handoff': None, 'handoff_error': None, 'asked': False, 'pid': None,
            'cancel_requested': False, 'updated_at': time.time(),
        }), encoding='utf-8')
        worker = self.root / 'worker_stub.py'
        worker.write_text(
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from src.mcp_server.transcription import _read_job, _update_job\n"
            "path = Path(sys.argv[2])\n"
            "def begin(job):\n"
            "    job['pid'] = os.getpid()\n"
            "    job['stage'] = 'transcribe'\n"
            "    job.setdefault('progress_events', []).append({'stage': 'transcribe', 'status': 'started'})\n"
            "_update_job(path, begin)\n"
            "for _ in range(300):\n"
            "    if _read_job(path).get('cancel_requested'):\n"
            "        def stop(job):\n"
            "            job['status'] = 'cancelled'\n"
            "            job['error'] = '轉錄已取消。'\n"
            "        _update_job(path, stop)\n"
            "        raise SystemExit(0)\n"
            "    time.sleep(0.05)\n"
            "def finish(job):\n"
            "    if job.get('status') == 'running':\n"
            "        job['status'] = 'completed'\n"
            "        job['stage'] = 'completed'\n"
            "_update_job(path, finish)\n",
            encoding='utf-8',
        )
        launcher = self.root / 'launch.py'
        pidfile = self.root / 'pid.txt'
        launcher.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from src.mcp_server.transcription import spawn_detached\n"
            "pid = spawn_detached(Path(sys.argv[2]), command=[sys.executable, sys.argv[3], sys.argv[1], sys.argv[2]])\n"
            "Path(sys.argv[4]).write_text(str(pid), encoding='utf-8')\n",
            encoding='utf-8',
        )
        completed = subprocess.run(
            [sys.executable, str(launcher), str(REPO), str(job_path), str(worker), str(pidfile)],
            check=False, text=True, capture_output=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        pid = int(pidfile.read_text(encoding='utf-8'))
        self.addCleanup(lambda: os.kill(pid, 15) if _pid_alive(pid) else None)
        self.assertTrue(_pid_alive(pid))
        follower = TranscriptionManager(jobs_dir=jobs, spawn=lambda _path: os.getpid())
        deadline = time.monotonic() + 5
        stage = 'queued'
        while time.monotonic() < deadline and stage != 'transcribe':
            stage = follower.status(job_id)['stage']
            time.sleep(0.05)
        self.assertEqual(follower.status(job_id)['status'], 'running')
        self.assertEqual(stage, 'transcribe')
        self.assertTrue(_pid_alive(pid))
        self.assertEqual(follower.cancel(job_id)['status'], 'cancelling')
        deadline = time.monotonic() + 5
        status = follower.status(job_id)
        while time.monotonic() < deadline and status['status'] == 'running':
            time.sleep(0.05)
            status = follower.status(job_id)
        self.assertEqual(status['status'], 'cancelled')
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.05)
        self.assertFalse(_pid_alive(pid))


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
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = TranscriptionManager(jobs_dir=Path(self.temp.name))
        self.job_id = 'test-job'
        self.meeting = {'id': '/tmp/fake-meeting'}
        self.seed_job()
        self.profiles = [{'key': 'example', 'label': '示範提示詞', 'available': True}]
        self.calls = []

    def seed_job(self, **overrides):
        payload = {
            'job_id': self.job_id, 'meeting': self.meeting, 'status': 'completed',
            'language': 'auto', 'stage': 'completed', 'progress_events': [],
            'error': None, 'backend': 'CPU', 'files': {}, 'handoff': None,
            'handoff_error': None, 'asked': False, 'pid': None, 'cancel_requested': False,
        }
        payload.update(overrides)
        path = self.manager.jobs_dir / f'{self.job_id}.json'
        path.write_text(json.dumps(payload), encoding='utf-8')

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
                                             'handoff_error': self.manager.status(self.job_id)['handoff_error']})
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

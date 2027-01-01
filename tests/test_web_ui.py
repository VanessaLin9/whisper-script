"""Isolated HTTP contract tests for the local Meeting Desk interface."""
import io
import errno
import socket
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import types
import wave
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from src.desktop.service import DesktopService
from src.web_ui.server import WebServer
from src.model_download import ModelDownloader
from src.cuda_accelerator import CudaDownloader
from src.transcription import Stage, TranscriptionError


def minimal_wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b'\x00\x00' * 800)
    return buffer.getvalue()


class WebUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        repo = base / 'repo'
        repo.mkdir()
        (base / 'whisper' / 'models').mkdir(parents=True)
        (base / 'whisper' / 'models' / 'ggml-medium.bin').write_bytes(b'fake model')
        (base / 'whisper' / 'models' / 'ggml-small.bin').write_bytes(b'fake model')
        self.root = base / 'meetings'
        config = base / 'config'
        data = base / 'data'
        config.mkdir()
        data.mkdir()
        env = patch.dict('os.environ', {'WHISPER_SCRIPT_CONFIG_DIR':str(config),
                                        'WHISPER_SCRIPT_DATA_DIR':str(data),
                                        'MEETING_RECORDS_DIR':str(self.root),
                                        'PROMPT_NOTES_DIR':str(base / 'notes')})
        env.start()
        self.addCleanup(env.stop)
        self.service_settings = {'output_root':str(self.root), 'whisper_root':str(base / 'whisper')}
        service_factory = lambda: DesktopService(repo, self.service_settings)
        self.server = WebServer.__new__(WebServer)
        self.server.server_address = ('127.0.0.1', 8765)
        self.server.server_port = 8765
        self.server.token = 'test-session-token'
        self.server.service_factory = service_factory
        self.server.process_lock = threading.Lock()
        self.server.processes = {}
        self.server.uploads = {}

        self.server.window_controls = None
        self.server.reveal_lock = threading.Lock()
        self.server.reveal_request = None
        self.server.downloader = ModelDownloader(folder=data / 'whisper' / 'models')
        self.server.cuda_downloader = CudaDownloader(folder=data / 'accelerators' / 'cuda')
        self.port = 8765
        self.host = '127.0.0.1:8765'

    def test_meeting_poll_preserves_selection_and_skips_unsafe_refreshes(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is unavailable')
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('setInterval(pollMeetings,5000)', source)
        script = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const polling = source.split('async function pollMeetings() {')[1].split('if(token) setInterval(pollMeetings,5000);')[0];
const original = {id:'one', title:'Example', status:'old'};
const latest = {id:'one', title:'Example', status:'new'};
const extra = {id:'two', title:'Another', status:'new'};
let rows = [original], requests = 0, renders = 0, details = 0, chooses = 0, resolveRequest;
let deferred = false, dialog = false;
const context = {
  document: {hidden:false, querySelector:()=>dialog ? {} : null},
  $:()=>({hidden:true}), busy:false, processId:null, meetingsLoading:false,
  meetings:[original], selected:original, action:async()=>{
    requests++;
    if(deferred) return new Promise(resolve=>{resolveRequest=resolve});
    return {meetings:rows};
  },
  renderMeetings:()=>{renders++}, renderSelectedMeeting:()=>{details++},
  choose:async()=>{chooses++},
};
vm.createContext(context);
vm.runInContext('async function pollMeetings() {'+polling, context);
(async()=>{
  await context.pollMeetings();
  assert.equal(renders,0);
  rows=[latest,extra];
  await context.pollMeetings();
  assert.equal(renders,1);
  assert.equal(details,1);
  assert.equal(context.selected.status,'new');
  assert.equal(chooses,0);
  context.document.hidden=true;
  await context.pollMeetings();
  context.document.hidden=false; dialog=true;
  await context.pollMeetings();
  dialog=false; context.busy=true;
  await context.pollMeetings();
  context.busy=false;
  assert.equal(requests,2);
  deferred=true;
  const pending=context.pollMeetings();
  await Promise.resolve();
  await context.pollMeetings();
  assert.equal(requests,3);
  dialog=true;
  resolveRequest({meetings:[original]});
  await pending;
  assert.equal(renders,1);
  assert.equal(context.meetings.length,2);
  assert.equal(context.meetingsLoading,0);
})().catch(error=>{console.error(error);process.exitCode=1});
'''
        app = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js'
        result = subprocess.run([node, '-e', script, str(app)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_one_click_upload_and_output_path_controls(self):
        wav = minimal_wav_bytes()
        source = io.BytesIO(wav)
        path = self.server.upload_audio(source, len(wav), 'sample.wav')
        self.assertTrue(Path(path).is_file())
        with patch.object(self.server, 'start_process', return_value='job'):
            result = self.server.one_click(path, title='sample')
        self.assertEqual(result['id'], 'job')
        self.assertFalse(Path(path).exists())
        self.assertTrue(Path(result['meeting']['id']).is_relative_to(self.root.resolve()))
        for filename in ('notes.txt', '../outside.wav', 'outside\\bad.wav'):
            with self.assertRaises(ValueError):
                self.server.upload_audio(io.BytesIO(b'x'), 1, filename)

    def test_duplicate_import_response_points_to_existing_meeting(self):
        audio = Path(self.temp.name) / 'sample.wav'
        audio.write_bytes(minimal_wav_bytes())
        request = {'action': 'import', 'path': str(audio), 'title': '示範會議',
                   'meeting_time': '2026-05-06 14:30'}
        status, raw = self.request('POST', '/api/action', request, self.server.token)
        self.assertEqual(status, 200)
        meeting = json.loads(raw)['meeting']
        saved_audio = next(Path(meeting['id']).glob('*.wav'))
        before = saved_audio.read_bytes()
        status, raw = self.request('POST', '/api/action', request, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(result['existing_meeting'], {'id': meeting['id'], 'title': meeting['title']})
        self.assertIn('不會覆蓋原本的檔案', result['error'])
        self.assertNotIn(meeting['id'], result['error'])
        self.assertEqual(saved_audio.read_bytes(), before)

        renamed = Path(self.temp.name) / 'renamed.wav'
        renamed.write_bytes(minimal_wav_bytes())
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'import', 'path': str(renamed), 'title': '改名後的同一錄音',
                                    'meeting_time': '2026-05-07 09:00'}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(result['existing_meeting']['id'], meeting['id'])
        self.assertIn('已經匯入過了', result['error'])

    def test_notes_preview_tab_and_import_selection(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        html = (static / 'index.html').read_text(encoding='utf-8')
        js = (static / 'app.js').read_text(encoding='utf-8')
        self.assertIn('data-kind="notes" type="button" role="tab">會議記錄', html)
        self.assertIn("notes:'會議記錄'", js)
        self.assertIn("const first=selected.notes?'notes'", js)
        self.assertIn("if(name==='import_notes'&&data.meeting?.notes) await loadPreview('notes')", js)
        self.assertIn("button.disabled=!available", js)

        audio = Path(self.temp.name) / 'preview.wav'
        audio.write_bytes(minimal_wav_bytes())
        meeting = self.server.service_factory().import_audio(str(audio), '示範會議', '2026-05-06 14:30')['meeting']
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'preview', 'folder': meeting['id'], 'kind': 'notes'}, self.server.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['text'], '尚未匯入會議記錄。')

    def test_upload_date_name_takes_priority_over_missing_metadata_and_modified_time(self):
        wav = minimal_wav_bytes()
        path = self.server.upload_audio(io.BytesIO(wav), len(wav), '2026-05-06_1430_討論.wav',
                                        1_700_000_000_000)
        with patch('src.desktop.service.subprocess.run', side_effect=OSError('ffprobe unavailable')), \
             patch.object(self.server, 'start_process', return_value='job'):
            result = self.server.one_click(path)
        self.assertEqual(result['meeting']['title'], '2026-05-06_1430_討論')
        self.assertEqual(result['meeting']['date'], '2026-05-06 14:30')
        self.assertFalse(Path(path).exists())

    def test_upload_modified_time_precedes_temporary_file_time(self):
        wav = minimal_wav_bytes()
        path = self.server.upload_audio(io.BytesIO(wav), len(wav), 'discussion.wav', 1_700_000_000_000)
        with patch('src.desktop.service.subprocess.run', side_effect=OSError('ffprobe unavailable')), \
             patch.object(self.server, 'start_process', return_value='job'):
            result = self.server.one_click(path)
        self.assertEqual(result['meeting']['title'], 'discussion')
        self.assertEqual(
            result['meeting']['date'],
            datetime.fromtimestamp(1_700_000_000).astimezone().strftime('%Y-%m-%d %H:%M'),
        )

    def test_one_click_windows_without_nvidia_simulation(self):
        wav = minimal_wav_bytes()
        path = self.server.upload_audio(io.BytesIO(wav), len(wav), '2026-05-06_1430_討論.wav')
        with patch('src.platform_support.is_windows', return_value=True), \
             patch('src.desktop.service.is_windows', return_value=True), \
             patch('src.desktop.service.detect_nvidia', return_value=False), \
             patch('src.web_ui.server.detect_nvidia', return_value=False), \
             patch.object(self.server, 'start_process', return_value='job'):
            result = self.server.one_click(path)
        self.assertEqual(result['meeting']['date'], '2026-05-06 14:30')
        self.assertEqual(result['meeting']['title'], '2026-05-06_1430_討論')

    def test_busy_one_click_removes_uploaded_file(self):
        path = self.server.upload_audio(io.BytesIO(b'audio'), 5, 'sample.wav')
        with patch.object(self.server, 'has_active_process', return_value=True):
            with self.assertRaisesRegex(ValueError, '已有轉錄工作'):
                self.server.one_click(path)
        self.assertFalse(Path(path).exists())
        self.assertNotIn(path, self.server.uploads)

    def test_upload_disk_check_and_write_failure_are_chinese_and_clean(self):
        with patch('src.web_ui.server.shutil.disk_usage', return_value=types.SimpleNamespace(free=1)), \
             patch('src.web_ui.server.tempfile.NamedTemporaryFile') as create:
            with self.assertRaisesRegex(ValueError, '暫存空間不足'):
                self.server.upload_audio(io.BytesIO(b'audio'), 5, 'sample.wav')
            create.assert_not_called()
        class FailingStream(io.BytesIO):
            def read(self, size=-1):
                raise OSError(errno.ENOSPC, 'No space left on device')
        from src.web_ui import server as server_module
        created = []
        original_create = server_module.tempfile.NamedTemporaryFile
        def remember_file(*args, **kwargs):
            target = original_create(*args, **kwargs)
            created.append(Path(target.name))
            return target
        with patch('src.web_ui.server.tempfile.NamedTemporaryFile', side_effect=remember_file):
            with self.assertRaisesRegex(ValueError, '暫存空間不足'):
                self.server.upload_audio(FailingStream(b'audio'), 5, 'sample.wav')
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())
        self.assertFalse(self.server.uploads)

    def test_meeting_paths_available_after_reload(self):
        audio = Path(self.temp.name) / 'sample.wav'
        audio.write_bytes(minimal_wav_bytes())
        service = self.server.service_factory()
        folder = Path(service.import_audio(str(audio), 'sample', '2026-05-06 14:30')['meeting']['id'])
        paths = service.paths(folder)
        paths['raw'].write_text('raw', encoding='utf-8')
        paths['srt'].write_text('srt', encoding='utf-8')
        status, body = self.request('POST', '/api/action', {'action': 'list'}, self.server.token)
        self.assertEqual(status, 200)
        meeting = json.loads(body)['meetings'][0]
        self.assertEqual(meeting['files'], {'raw': str(paths['raw']), 'srt': str(paths['srt'])})
        js = (Path(__file__).resolve().parents[1] / 'src/web_ui/static/app.js').read_text(encoding='utf-8')
        self.assertIn('const files=selected.files||{}', js)
        self.assertIn("$('outputFiles').hidden=!files.raw&&!files.srt", js)

    def test_delete_active_meeting_is_rejected_before_worker_takes_lock(self):
        audio = Path(self.temp.name) / 'sample.wav'
        audio.write_bytes(minimal_wav_bytes())
        service = self.server.service_factory()
        folder = Path(service.import_audio(str(audio), 'sample', '2026-05-06 14:30')['meeting']['id'])
        self.server.processes['pending'] = {'done': False, 'folder': str(folder)}
        status, body = self.request('POST', '/api/action', {'action': 'delete_meeting', 'folder': str(folder)}, self.server.token)
        self.assertEqual(status, 400)
        self.assertIn('仍在轉錄', json.loads(body)['error'])
        self.assertTrue(folder.exists())
    def request(self, method, path, body=None, token=None, host=None, origin=None):
        from src.web_ui.server import RequestHandler
        headers = {'Host':host or self.host}
        if token is not None:
            headers['X-Meeting-Desk-Token'] = token
        if origin is not None:
            headers['Origin'] = origin
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body).encode()
            headers['Content-Length'] = str(len(body))
        else:
            body = b''
        request = (f'{method} {path} HTTP/1.1\r\n' + ''.join(f'{k}: {v}\r\n' for k,v in headers.items()) + '\r\n').encode() + body
        class MemoryConnection:
            def __init__(self, raw):
                self.input = io.BytesIO(raw)
                self.output = io.BytesIO()
            def makefile(self, mode, buffering=-1):
                return self.input if 'r' in mode else self.output
            def sendall(self, value):
                self.output.write(value)
            def close(self):
                pass
        connection = MemoryConnection(request)
        RequestHandler(connection, ('127.0.0.1', 12345), self.server)
        raw = connection.output.getvalue()
        status = int(raw.split(b' ',2)[1])
        return status, raw.split(b'\r\n\r\n',1)[1]

    def test_binds_only_ipv4_loopback(self):
        with patch('src.web_ui.server.ThreadingHTTPServer.__init__', return_value=None) as init, \
             patch.object(WebServer, 'server_port', 8765, create=True), \
             patch('src.web_ui.server.write_session'):
            WebServer(8765, self.server.service_factory)
        self.assertEqual(init.call_args.args[0], ('127.0.0.1', 8765))
        self.assertEqual(WebServer.address_family, socket.AF_INET)

    def test_missing_and_wrong_tokens_rejected(self):
        for token in (None, 'wrong'):
            status, _ = self.request('POST','/api/action',{'action':'list'},token)
            self.assertIn(status, (401,403))

    def test_audio_upload_requires_token(self):
        status, _ = self.request('POST', '/api/audio/upload', token=None)
        self.assertEqual(status, 401)

    def test_reveal_requires_token_and_valid_section(self):
        status, _ = self.request('POST', '/api/ui/reveal', {'section':'gpu'})
        self.assertEqual(status, 401)
        status, raw = self.request('POST', '/api/ui/reveal', {'section':'other'}, self.server.token)
        self.assertEqual(status, 400)
        self.assertIn('section', json.loads(raw)['error'])

    def test_reveal_gpu_states_do_not_start_or_remove_package(self):
        for detected, package, download, expected, highlight in [
            (True, '未下載', 'idle', '736 MB', 'downloadGpu'),
            (True, '已安裝', 'idle', '已就緒', 'gpuSection'),
            (False, '未下載', 'idle', 'small', 'gpuSection'),
            (True, '損毀', 'idle', '移除套件', 'removeGpu'),
            (True, '未下載', 'downloading', '正在下載', 'gpuProgress'),
        ]:
            environment = {'gpu': {'detected':detected, 'package_status':package}, 'recommended_model':'medium'}
            self.server.service_factory = lambda: types.SimpleNamespace(environment=lambda: environment)
            with patch('src.web_ui.server.is_windows', return_value=True), \
                 patch('src.web_ui.server.is_macos', return_value=False), \
                 patch.object(self.server.cuda_downloader, 'snapshot', return_value={'status':download}), \
                 patch.object(self.server.cuda_downloader, 'start') as start, \
                 patch.object(self.server.cuda_downloader, 'remove') as remove:
                status, raw = self.request('POST', '/api/ui/reveal', {'section':'gpu'}, self.server.token)
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertEqual({data[key] for key in ('ok','opened')}, {True})
            self.assertFalse(data['focused'])
            self.assertEqual(data['section'], 'gpu')
            self.assertIn(expected, data['message'])
            self.assertEqual(data['gpu']['downloading'], download == 'downloading')
            status, raw = self.request('GET', '/api/ui/reveal', token=self.server.token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)['request']['highlight'], highlight)
            start.assert_not_called()
            remove.assert_not_called()

    def test_reveal_gpu_states_follow_mac_and_linux_without_host_dependency(self):
        environment = {'gpu': {'detected': False, 'package_status': '未下載'}, 'recommended_model': 'medium'}
        self.server.service_factory = lambda: types.SimpleNamespace(environment=lambda: environment)
        cases = [
            (False, True, 'Mac 會自動使用 Metal'),
            (False, False, 'Linux 電腦使用 CPU'),
        ]
        for windows, macos, expected in cases:
            with self.subTest(expected=expected), \
                 patch('src.web_ui.server.is_windows', return_value=windows), \
                 patch('src.web_ui.server.is_macos', return_value=macos), \
                 patch.object(self.server.cuda_downloader, 'snapshot', return_value={'status': 'idle'}):
                status, raw = self.request('POST', '/api/ui/reveal', {'section': 'gpu'}, self.server.token)
            self.assertEqual(status, 200)
            self.assertIn(expected, json.loads(raw)['message'])

    def test_frontend_reveal_contract(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        js = (static / 'app.js').read_text(encoding='utf-8')
        html = (static / 'index.html').read_text(encoding='utf-8')
        css = (static / 'style.css').read_text(encoding='utf-8')
        for phrase in ('window.meetingDeskRevealSettings', '/api/ui/reveal', 'downloadGpu', 'gpuProgress', 'settingsRevealHint', 'reveal-highlight'):
            self.assertIn(phrase, js)
        self.assertIn('id="settingsRevealHint"', html)
        self.assertIn('.reveal-highlight', css)

    def test_next_highlight_only_animates_outline_opacity(self):
        css = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.next-highlight{position:relative}', css)
        self.assertIn('.next-highlight::after{content:"";position:absolute;inset:-4px;', css)
        self.assertIn('.next-highlight::after', css)
        self.assertIn('animation:next-highlight-blink', css)
        self.assertIn('@keyframes next-highlight-blink{to{opacity:1}}', css)
        self.assertIn('.reveal-highlight{', css)
        self.assertIn('animation:reveal-pulse', css)
        self.assertNotIn('animation:reveal-pulse', css.split('.next-highlight{', 1)[1])

    def test_advanced_language_setting_is_loaded_and_saved(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        js = (static / 'app.js').read_text(encoding='utf-8')
        html = (static / 'index.html').read_text(encoding='utf-8')
        self.assertIn('<details><summary>進階：轉錄語言</summary>', html)
        for code in ('auto', 'zh', 'en'):
            self.assertIn(f'<option value="{code}">', html)
        self.assertIn("$('language').value=s.language||'auto'", js)
        self.assertIn("language:$('language').value", js)

    def test_second_app_instance_forwards_pending_reveal(self):
        from src.web_ui import __main__ as entry
        fake_webview = types.SimpleNamespace(create_window=Mock(), start=Mock())
        with patch.dict('sys.modules', {'webview':fake_webview}), \
             patch.object(entry, 'file_lock', side_effect=ValueError('busy')), \
             patch.object(entry, 'take_pending', return_value='gpu'), \
             patch.object(entry, 'read_session', return_value={'port':8765, 'token':'dummy', 'pid':1}), \
             patch.object(entry, 'send_reveal', return_value={'ok':True}) as send, \
             patch.object(entry, '_show_instance_busy') as busy:
            self.assertEqual(entry.main(['--app']), 0)
        send.assert_called_once()
        busy.assert_not_called()

    def test_model_apis_require_token_and_same_origin(self):
        paths = [('GET', '/api/setup', None), ('GET', '/api/agent-connection', None), ('GET', '/api/model/status', None),
                 ('POST', '/api/model/start', {'model':'small'}),
                 ('POST', '/api/model/cancel', {}),
                 ('POST', '/api/model/delete', {'model':'small'}),
                 ('POST', '/api/setup/complete', {'model':'small','output_root':str(self.root)})]
        for method, path, body in paths:
            status, _ = self.request(method, path, body, token=None)
            self.assertEqual(status, 401, path)
            status, _ = self.request(method, path, body, token=self.server.token,
                                     origin='https://evil.example')
            self.assertEqual(status, 403, path)

    def test_agent_connection_endpoint_is_read_only(self):
        status, raw = self.request('GET', '/api/agent-connection', token=self.server.token)
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertIn(data['status'], ('尚未接上', '可以接上'))
        self.assertIn('meeting-desk', json.loads(data['config_json'])['mcpServers'])
        self.assertFalse((Path(self.temp.name) / 'config/desktop_settings.json').exists())

    def test_gpu_status_and_settings(self):
        with patch('src.web_ui.server.detect_nvidia', return_value=True), \
             patch('src.web_ui.server.recommended_model', return_value='medium'), \
             patch('src.desktop.service.detect_nvidia', return_value=True):
            status, raw = self.request('GET', '/api/setup', token=self.server.token)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)['gpu']['offer'])
            self.assertEqual(json.loads(raw)['recommended_model'], 'medium')
            status, raw = self.request('GET', '/api/gpu/status', token=self.server.token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)['package_status'], '未下載')
            status, raw = self.request('POST', '/api/action', {'action':'settings', 'settings':{
                'output_root':str(self.root), 'whisper_root':str(Path(self.temp.name) / 'whisper'),
                'model':'small', 'threads':0, 'accelerator':'cpu', 'gpu_offer_answered':True}}, self.server.token)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)['settings']['accelerator'], 'cpu')

    def test_setup_status_in_development_does_not_create_model_folder(self):
        folder = Path(self.temp.name) / 'data' / 'whisper' / 'models'
        self.assertFalse(folder.exists())
        status, raw = self.request('GET', '/api/setup', token=self.server.token,
                                   origin='http://' + self.host)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)['wizard'])
        self.assertFalse(folder.exists())

    def test_packaged_settings_need_verified_model(self):
        with patch('src.web_ui.server.is_frozen', return_value=True), \
             patch('src.web_ui.server.verified_model', return_value=False):
            status, raw = self.request('POST', '/api/action', {'action':'settings', 'settings':{
                'output_root':str(self.root), 'whisper_root':str(Path(self.temp.name) / 'whisper'),
                'model':'small', 'threads':4}}, self.server.token)
        self.assertEqual(status, 400)
        self.assertIn('請先下載', json.loads(raw)['error'])

    def test_packaged_settings_allow_verified_model(self):
        with patch('src.web_ui.server.is_frozen', return_value=True), \
             patch('src.web_ui.server.verified_model', return_value=True):
            status, raw = self.request('POST', '/api/action', {'action':'settings', 'settings':{
                'output_root':str(self.root), 'whisper_root':str(Path(self.temp.name) / 'whisper'),
                'model':'small', 'threads':4}}, self.server.token)
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)['settings']['model'], 'small')

    def test_setup_completion_creates_absolute_meeting_folder(self):
        folder = Path(self.temp.name) / 'new' / 'meetings'
        self.assertFalse(folder.exists())
        with patch('src.web_ui.server.is_frozen', return_value=True), \
             patch('src.web_ui.server.verified_model', return_value=True):
            status, raw = self.request('POST', '/api/setup/complete', {
                'model':'small', 'output_root':str(folder), 'threads':4}, self.server.token)
            self.assertEqual(status, 200, raw)
            self.assertTrue(folder.is_dir())
            status, raw = self.request('POST', '/api/setup/complete', {
                'model':'small', 'output_root':'relative/path', 'threads':4}, self.server.token)
            self.assertEqual(status, 400)
            self.assertIn('絕對路徑', json.loads(raw)['error'])

    def test_current_model_cannot_be_deleted(self):
        self.service_settings['model'] = 'medium'
        with patch('src.web_ui.server.is_frozen', return_value=True):
            status, raw = self.request('POST', '/api/model/delete', {'model':'medium'}, self.server.token)
        self.assertEqual(status, 400)
        self.assertIn('不能刪除', json.loads(raw)['error'])

    def test_model_cannot_be_deleted_while_download_is_active(self):
        self.service_settings['model'] = 'medium'
        self.server.downloader.thread = Mock()
        self.server.downloader.thread.is_alive.return_value = True
        with patch('src.web_ui.server.is_frozen', return_value=True):
            status, raw = self.request('POST', '/api/model/delete', {'model':'small'}, self.server.token)
        self.assertEqual(status, 400)
        self.assertIn('模型工作結束', json.loads(raw)['error'])

    def test_bad_host_and_origin_rejected(self):
        for host, origin in [(f'evil.example:{self.port}',None), (self.host,'https://evil.example'),
                             (self.host,f'http://localhost:{self.port}')]:
            status, _ = self.request('POST','/api/action',{'action':'list'},self.server.token,host,origin)
            self.assertEqual(status,403)

    def test_window_controls_require_app_registration_token_and_same_origin(self):
        controls = {'close': Mock(), 'cancel_close': Mock(), 'destroy': Mock()}
        for path in ('/api/window/close', '/api/window/cancel-close'):
            status, _ = self.request('POST', path, {}, self.server.token)
            self.assertEqual(status, 404)
        self.server.window_controls = controls
        for path in ('/api/window/close', '/api/window/cancel-close'):
            for token in (None, 'wrong'):
                status, _ = self.request('POST', path, {}, token)
                self.assertEqual(status, 401)
            for host, origin in [(f'evil.example:{self.port}', None),
                                 (self.host, 'https://evil.example'),
                                 (self.host, f'http://localhost:{self.port}')]:
                status, _ = self.request('POST', path, {}, self.server.token, host, origin)
                self.assertEqual(status, 403)
        controls['close'].assert_not_called()
        controls['cancel_close'].assert_not_called()
        controls['destroy'].assert_not_called()

    def test_window_close_responds_before_destroy_on_another_thread(self):
        calls = []
        destroyed = threading.Event()
        release_destroy = threading.Event()
        request_thread = threading.current_thread()
        destroy_threads = []
        def close():
            calls.append('cancel')
        def destroy():
            calls.append('destroy')
            destroy_threads.append(threading.current_thread())
            destroyed.set()
            release_destroy.wait(2)
        self.server.window_controls = {'close': close, 'cancel_close': Mock(), 'destroy': destroy}
        try:
            status, raw = self.request('POST', '/api/window/close', {}, self.server.token,
                                       origin='http://' + self.host)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)['ok'])
            self.assertTrue(destroyed.wait(2))
            self.assertEqual(calls[0], 'cancel')
            self.assertIsNot(destroy_threads[0], request_thread)
        finally:
            release_destroy.set()

    def test_read_only_actions(self):
        for action, key in [('list','meetings'),('list_jobs','jobs'),('environment','settings')]:
            status, raw = self.request('POST','/api/action',{'action':action},self.server.token,
                                       origin='http://'+self.host)
            self.assertEqual(status,200)
            result = json.loads(raw)
            self.assertTrue(result['ok'])
            self.assertIn(key,result)

    def test_environment_reads_settings_again_for_each_request(self):
        settings_path = Path(self.temp.name) / 'config' / 'desktop_settings.json'
        settings_path.write_text(json.dumps({'model':'small'}), encoding='utf-8')
        status, raw = self.request('POST','/api/action',{'action':'environment'},self.server.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['settings']['model'], 'small')

        settings_path.write_text(json.dumps({'model':'large-v3'}), encoding='utf-8')
        status, raw = self.request('POST','/api/action',{'action':'environment'},self.server.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['settings']['model'], 'large-v3')

    def test_outside_meeting_folder_is_rejected_by_action(self):
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        status, raw = self.request('POST','/api/action',{'action':'preview','folder':str(outside),'kind':'raw'},self.server.token)
        self.assertEqual(status,400)
        self.assertIn('目前會議資料夾',json.loads(raw)['error'])

    def test_prompt_transfer_http_preview_apply_and_reload(self):
        def call(action, **fields):
            status, raw = self.request('POST', '/api/action', {'action':action, **fields}, self.server.token)
            self.assertEqual(status, 200, raw)
            return json.loads(raw)
        info = call('prompts_info')
        self.assertEqual(info['count'], 0)
        self.assertFalse(Path(info['path']).exists())
        call('create_prompt_template')
        self.assertIn('my-prompt', [item['key'] for item in call('environment')['profiles']])
        destination = Path(self.temp.name) / 'prompts.zip'
        export_preview = call('export_prompts', destination=str(destination))
        self.assertFalse(destination.exists())
        call('export_prompts', destination=str(destination), dry_run=False,
             preview_token=export_preview['preview_token'])
        preview = call('import_prompts', source=str(destination), on_conflict='rename')
        self.assertEqual(preview['counts']['conflict'], 1)
        self.assertEqual(call('prompts_info')['count'], 1)
        call('import_prompts', source=str(destination), on_conflict='rename', dry_run=False,
             preview_token=preview['preview_token'])
        self.assertEqual(len(call('environment')['profiles']), 3)
        with patch('src.desktop.service.open_directory') as opener:
            call('open_prompts_dir')
        opener.assert_called_once_with(Path(info['path']))
        for fields in ({'action':'export_prompts', 'destination':'relative'},
                       {'action':'import_prompts', 'source':str(destination), 'dry_run':False}):
            status, raw = self.request('POST', '/api/action', fields, self.server.token)
            self.assertEqual(status, 400, raw)
        status, _ = self.request('POST', '/api/action', {'action':'create_prompt_template'})
        self.assertEqual(status, 401)

    def test_prompt_management_guidance_and_preview_controls(self):
        static = Path(__file__).resolve().parents[1] / 'src/web_ui/static'
        html = (static / 'index.html').read_text(encoding='utf-8')
        js = (static / 'app.js').read_text(encoding='utf-8')
        for label in ('用範例開始', '從舊電腦匯入', '自己在資料夾新增', '衝突時另存新名稱'):
            self.assertIn(label, html)
        self.assertIn('檔案只會存在你的電腦；分享前請自行檢查內容', js)
        self.assertIn('preview_token:pending.preview_token', js)
        self.assertIn('仍要匯出全部', html)
        self.assertIn('排除這些提示詞後匯出', html)
        self.assertIn('on_warning,dry_run:false', js)
        self.assertIn("$('promptsSource').addEventListener('input',clearPromptPreview)", js)
        self.assertIn("$('renamePromptConflicts').addEventListener('change',clearPromptPreview)", js)
        self.assertIn('清洗可直接用內建校字，自訂提示詞為選用', html)
        self.assertNotIn('有了提示詞，才能建立清洗工作', html)
        self.assertIn('id="guideDismiss"', html)
        self.assertIn('id="promptsButton"', html)

    def test_static_homepage_loads(self):
        status, raw = self.request('GET','/')
        self.assertEqual(status,200)
        self.assertIn('Meeting Desk'.encode(),raw)
        self.assertIn(b'href="/favicon.ico"', raw)

    def test_favicon_is_served_without_token(self):
        status, raw = self.request('GET', '/favicon.ico')
        self.assertEqual(status, 200)
        self.assertGreater(len(raw), 0)
        icon = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'favicon.ico'
        self.assertEqual(raw, icon.read_bytes())

    def test_job_reveal_accepts_only_existing_inbox_job_id(self):
        job_id = 'clean-' + '0' * 32
        job_path = self.root / '.llm_jobs' / 'inbox' / f'{job_id}.json'
        job_path.parent.mkdir(parents=True)
        job_path.write_text('{}', encoding='utf-8')
        with patch('src.web_ui.server.show_in_folder') as reveal:
            status, _ = self.request('POST', '/api/job/reveal', {'job_id':job_id}, self.server.token)
            self.assertEqual(status, 200)
            reveal.assert_called_once_with(job_path.resolve())
        for invalid in ('../outside', 'notes-' + 'f' * 32):
            status, _ = self.request('POST', '/api/job/reveal', {'job_id':invalid}, self.server.token)
            self.assertEqual(status, 400)

    def test_new_wizard_text_uses_traditional_chinese(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        source = (static / 'index.html').read_text(encoding='utf-8') + \
                 (static / 'agent-guide.html').read_text(encoding='utf-8')
        for simplified in ('下载', '设置', '文件夹', '网络', '确认', '已经'):
            self.assertNotIn(simplified, source)
        self.assertIn('選擇辨識模型', source)

    def test_settings_save_closes_modal_before_model_download(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        js = (static / 'app.js').read_text(encoding='utf-8')
        html = (static / 'index.html').read_text(encoding='utf-8')
        save = js.split("bind('saveSettings'", 1)[1].split('async function saveCurrentSettings()', 1)[0]
        self.assertIn("closeDialog('settingsDialog')", save)
        self.assertLess(save.index("closeDialog('settingsDialog')"), save.index('showWizard(3)'))
        self.assertIn('id="wizardResume"', html)
        self.assertIn('繼續下載', html)
        self.assertIn('id="wizardReturn"', html)
        self.assertIn('返回工作台', html)

    def test_feedback_for_gpu_connection_audio_and_duplicate_import(self):
        static = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        js = (static / 'app.js').read_text(encoding='utf-8')
        html = (static / 'index.html').read_text(encoding='utf-8')
        css = (static / 'style.css').read_text(encoding='utf-8')
        gpu = js.split('async function pollGpu()', 1)[1].split("bind('downloadGpu'", 1)[0]
        self.assertIn("if($('noticeText').textContent===gpuDownloadNotice)notify('')", gpu)
        self.assertIn("state.status==='failed')notify(", gpu)
        agent = js.split('async function testAgentConnection()', 1)[1].split('const progressLabels', 1)[0]
        for expected in ('檢查中…', '檢查通過', '檢查未通過', '檢查失敗',
                         "new Date().toLocaleTimeString('zh-TW')", '.disabled=true', '.disabled=false'):
            self.assertIn(expected, agent)
        audio = js.split('async function chooseAudioFile()', 1)[1].split("bind('browseAudio'", 1)[0]
        self.assertLess(audio.index("'載入中…'"), audio.index("api('/api/audio/select'"))
        self.assertIn("$('chosenAudio').textContent=data.path", audio)
        self.assertIn("$('audioFile').addEventListener('cancel'", js)
        self.assertIn("e.existingMeeting?.id?'info':'error'", js)
        self.assertIn('function formatLastSeen(value)', js)
        self.assertIn("resolvedOptions().timeZone", js)
        self.assertNotIn("timeZoneName:'short'", js)
        self.assertIn('上次連線：', js)
        self.assertNotIn("toLocaleString('zh-TW')", js)
        self.assertIn('class="profile-row clean-profile-row"', html)
        self.assertIn('.clean-profile-row{width:min(330px,100%)}', css)
        self.assertIn('.clean-profile-row select{max-width:none}', css)

    def test_download_cancel_resume_and_workbench_return_contract(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('function cancelledDownloadMessage(downloaded)', source)
        self.assertIn('已取消下載。已下載 ', source)
        self.assertIn('可以稍後續傳。', source)
        self.assertIn("$('wizardCancel').disabled=!active", source)
        self.assertIn("$('wizardCancel').hidden=!active", source)
        self.assertIn("if($('wizardCancel').disabled||$('wizardCancel').hidden)", source)
        self.assertIn('downloadCancelling=true', source)
        self.assertIn("if(downloadCancelling){$('wizardDownloadText').textContent='正在取消下載…'", source)
        self.assertIn("$('wizardCancel').disabled=!active||cancelling", source)
        self.assertIn("await pollModelDownload();", source.split('async function cancelModelDownload()', 1)[1])
        self.assertIn("wizardResume').addEventListener('click'", source)
        self.assertIn('function usableWorkbenchModelFrom(models, previous)', source)
        self.assertIn("mode==='settings'||!wizardNeeded", source)
        self.assertIn("await action('settings'", source.split('async function returnToWorkbench()', 1)[1])

    def test_download_ui_helpers_cover_cancel_size_and_fallback_model(self):
        source = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js'
        script = r'''
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function grab(name) {
  const start = src.indexOf('function ' + name);
  if (start < 0) throw new Error('missing ' + name);
  let i = src.indexOf('{', start), depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (!depth) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
eval(grab('formatSize'));
eval(grab('cancelledDownloadMessage'));
eval(grab('usableWorkbenchModelFrom'));
eval(grab('canReturnToWorkbenchFrom'));
eval(grab('downloadCancelActive'));
const cancelled = cancelledDownloadMessage(406800000);
if (!cancelled.includes('407 MB') || !cancelled.includes('可以稍後續傳')) throw new Error(cancelled);
if (cancelledDownloadMessage(0) !== '已取消下載。可以稍後續傳。') throw new Error('zero');
const models = {medium:{downloaded:true}, small:{downloaded:false}};
if (usableWorkbenchModelFrom(models, 'medium') !== 'medium') throw new Error('prefer previous');
if (usableWorkbenchModelFrom({medium:{downloaded:false}, small:{downloaded:true}}, 'medium') !== 'small') throw new Error('fallback');
if (usableWorkbenchModelFrom({medium:{downloaded:false}, small:{downloaded:false}}, 'medium') !== null) throw new Error('none');
if (!canReturnToWorkbenchFrom('settings', false, models, 'medium')) throw new Error('settings return');
if (canReturnToWorkbenchFrom('first', true, {medium:{downloaded:false}, small:{downloaded:false}}, null)) throw new Error('no fallback');
if (downloadCancelActive('cancelled') || downloadCancelActive('idle')) throw new Error('cancel inactive');
if (!downloadCancelActive('downloading')) throw new Error('cancel active');
'''
        import subprocess
        result = subprocess.run(['node', '-e', script, str(source)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_model_cancel_api_is_idempotent_and_reports_partial_bytes(self):
        folder = Path(self.temp.name) / 'data' / 'whisper' / 'models'
        folder.mkdir(parents=True, exist_ok=True)
        partial = b'partial-model-bytes'
        (folder / 'ggml-small.bin.part').write_bytes(partial)
        self.server.downloader = ModelDownloader(folder=folder)
        status, raw = self.request('GET', '/api/model/status', token=self.server.token)
        self.assertEqual(status, 200)
        idle = json.loads(raw)
        self.assertEqual(idle['partial_bytes'], len(partial))
        self.assertEqual(idle['downloaded'], len(partial))
        self.server.downloader._set(status='cancelled', model='small', downloaded=0,
                                    total=idle.get('total') or 1, error='已取消下載。可以稍後續傳。')
        for _ in range(2):
            status, raw = self.request('POST', '/api/model/cancel', {}, self.server.token)
            self.assertEqual(status, 200, raw)
            payload = json.loads(raw)
            self.assertTrue(payload['ok'])
            self.assertEqual(payload['status'], 'cancelled')
            self.assertEqual(payload['downloaded'], len(partial))
            self.assertEqual(payload['partial_bytes'], len(partial))
        status, raw = self.request('GET', '/api/model/status', token=self.server.token)
        self.assertEqual(json.loads(raw)['status'], 'cancelled')
        self.assertEqual(json.loads(raw)['downloaded'], len(partial))

    def test_refresh_setup_preserves_chosen_wizard_model(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn("radio.addEventListener('change',()=>{wizardModelChosen=true;wizardModel=selectedWizardModel();})", source)
        refresh = source.split('async function refreshSetup(){', 1)[1].split('async function startModelDownload()', 1)[0]
        self.assertIn('if(!wizardModelChosen){', refresh)
        self.assertIn('wizardModel=preferred;', refresh.split('if(!wizardModelChosen){', 1)[1].split('}', 1)[0])

    def test_builtin_prompt_is_available_and_next_action_highlighted(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        update_actions = source.split('function updateActions() {', 1)[1].split('async function choose(id) {', 1)[0]
        self.assertIn("const nextId=!m.prepared?'process'", update_actions)
        self.assertIn("$('handoffClean').disabled=!ready", update_actions)
        self.assertIn("$('profile').value=cleanProfileKey(environment.profiles||[],previous,selected?.profile)", source)
        self.assertIn('不清洗、直接使用 TXT／SRT 也可以', source)

    def test_clean_profile_defaults_and_keeps_valid_selection(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is unavailable')
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        script = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const helper = source.split('function cleanProfileKey(')[1].split('async function loadEnvironment()', 1)[0];
const context = vm.createContext({});
vm.runInContext('function cleanProfileKey('+helper, context);
const choose = context.cleanProfileKey;
const profiles = [
  {key:'builtin-proofread', available:true},
  {key:'custom', available:true},
  {key:'disabled', available:false},
];
assert.equal(choose(profiles), 'builtin-proofread');
assert.equal(choose(profiles, '', 'custom'), 'custom');
assert.equal(choose(profiles, 'builtin-proofread', 'custom'), 'builtin-proofread');
assert.equal(choose(profiles, 'custom', 'builtin-proofread'), 'custom');
assert.equal(choose(profiles, 'disabled', 'custom'), 'custom');
assert.equal(choose([{key:'custom', available:true}]), 'custom');
assert.equal(choose([{key:'disabled', available:false}]), '');
'''
        result = subprocess.run([node, '-e', script, str(Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_save_edit_keeps_current_preview_tab(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        save_edit = source.split('async function saveEdit() {', 1)[1].split('async function startProcess(', 1)[0]
        choose = source.split('async function choose(id) {', 1)[1].split('function renderSelectedMeeting() {', 1)[0]
        self.assertIn('const editedKind=previewKind;', save_edit)
        self.assertIn("await loadPreview(data.kind==='corrected'?'corrected':editedKind);", save_edit)
        self.assertIn('const keepKind=selected&&selected.id===id?previewKind:null;', choose)
        self.assertIn('if(keepKind&&previewAvailable(selected, keepKind)) { await loadPreview(keepKind); return; }', choose)
        swift = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        save = swift.split('func saveEdit(_ draft: EditDraft, text: String, cues: [SubtitleCue], failed: @escaping (String) -> Void) {', 1)[1].split('func chooseAudio() {', 1)[0]
        refresh = swift.split('func refresh() {', 1)[1].split('func ensureMeetingListUpdates() {', 1)[0]
        self.assertIn('self.previewKind = result["kind"] as? String ?? draft.kind', save)
        self.assertIn('self.readPreview()', refresh)
        self.assertNotIn('preferredPreviewKind', save)
        self.assertNotIn('preferredPreviewKind', refresh)

    def test_cleaned_import_buttons_stay_available_after_prepare(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / 'src' / 'web_ui' / 'static' / 'index.html').read_text(encoding='utf-8')
        js = (root / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        actions = js.split('function updateActions() {', 1)[1].split('function previewAvailable(', 1)[0]
        self.assertIn('id="importJob"', html)
        self.assertIn('id="importCleaned"', html)
        self.assertIn('匯入清洗工作結果', html)
        self.assertIn('從本機 TXT 匯入', html)
        self.assertNotIn('重新檢查清洗稿', html)
        self.assertIn("$('importJob').hidden=!m.prepared;", actions)
        self.assertIn("$('importCleaned').hidden=!m.prepared;", actions)
        self.assertNotIn("$('importJob').hidden=!m.prepared||!!m.cleaned;", actions)
        self.assertNotIn("$('importCleaned').hidden=!m.cleaned;", actions)
        self.assertIn("if(['import_job','import_cleaned'].includes(name)&&data.meeting?.cleaned) await loadPreview('cleaned');", js)
        self.assertIn("if(selected.cleaned){try{path=(await action('preview',{folder:selected.id,kind:'cleaned'})).path||'';}catch(_){path='';}}", js)
        self.assertIn('openDialog(\'cleanedDialog\')', js)
        self.assertIn('id="review"', html)

    def test_cleaned_edit_copy_matches_review_flow(self):
        root = Path(__file__).resolve().parents[1]
        web = (root / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        swift = (root / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        self.assertIn("previewKind==='cleaned'?'儲存後會更新目前的清洗稿，舊版保留；請重新檢查並確認清洗稿。'", web)
        self.assertIn("cleaned?'清洗稿已更新，請重新檢查並確認。'", web)
        self.assertIn('desk.profile = desk.cleanProfile(for: desk.meeting)', swift)
        self.assertIn('self.profile = self.cleanProfile(for: self.meeting, previous: self.profile)', swift)
        self.assertIn('draft.kind == "cleaned" ? "編輯清洗稿"', swift)
        self.assertIn('儲存後會更新目前的清洗稿，舊版保留；請重新檢查並確認清洗稿。', swift)

    def test_builtin_review_does_not_highlight_notes_button(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        actions = source.split('function updateActions() {', 1)[1].split('async function choose(id) {', 1)[0]
        self.assertIn("notesReady=!!$('notesFormat').value", actions)
        self.assertIn("m.reviewed&&!m.notes?'handoffNotes'", actions)
        self.assertNotIn("m.reviewed?'handoffNotes'", actions)
        self.assertIn("$('handoffNotes').disabled=!notesReady", actions)
        self.assertIn("$('handoffNotes').hidden=!m.reviewed", actions)
        self.assertIn("name==='review'?data.next_step:success", source)
        swift = (Path(__file__).resolve().parents[1] / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        stage_actions = swift.split('func meetingStageActions(_ meeting: Meeting) -> some View {', 1)[1].split('func step(', 1)[0]
        has_notes = stage_actions.split('case .hasNotes:', 1)[1]
        pending_notes = stage_actions.split('case .pendingNotes:', 1)[1].split('case .hasNotes:', 1)[0]
        self.assertIn('DeskPrimaryButtonStyle()', pending_notes)
        self.assertNotIn('DeskPrimaryButtonStyle()', has_notes)
        self.assertIn('DeskSecondaryButtonStyle()', has_notes)

    def test_notes_handoff_highlight_clears_after_notes_exist(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is unavailable')
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('if(selected) renderSelectedMeeting();', source.split('async function pollMeetings() {', 1)[1])
        self.assertIn("if(name==='import_notes'&&data.meeting?.notes) await loadPreview('notes')", source)
        script = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const update = source.split('function updateActions() {')[1].split('function previewAvailable(')[0];
const ids = ['profile','notesFormat','retranscribe','process','cleanActions','handoffClean','importJob','importCleaned','review','reviewedBadge','notesOptions','handoffNotes','importNotes','actionHint','step1','step2','step3','step4','kinds','edit'];
function makeNode(id) {
  const classes = new Set();
  return {
    id, hidden:false, disabled:false, title:'', textContent:'',
    classList:{
      add:(name)=>classes.add(name),
      remove:(name)=>classes.delete(name),
      toggle:(name,on)=>{ if(on) classes.add(name); else classes.delete(name); },
      contains:(name)=>classes.has(name),
    },
    querySelectorAll:()=>[],
    setAttribute(){}, removeAttribute(){},
  };
}
const nodes = Object.fromEntries(ids.map(id=>[id, makeNode(id)]));
nodes.profile.value = 'builtin-proofread';
nodes.notesFormat.value = 'auto';
nodes.kinds.querySelectorAll = ()=>[];
const highlights = [];
const context = {
  selected:null, preview:null, previewKind:null, busy:false, processId:null, agentConnection:null,
  actionButtons:[],
  kindLabels:{raw:'原始稿',prepared:'預清洗稿',corrected:'人工訂正',cleaned:'清洗稿',notes:'會議記錄',srt:'時間軸'},
  $:(id)=>nodes[id],
  document:{querySelectorAll:(sel)=>{
    if(sel==='.next-highlight') return highlights.filter(node=>node.classList.contains('next-highlight'));
    return [];
  }},
};
for (const node of Object.values(nodes)) highlights.push(node);
vm.createContext(context);
vm.runInContext('function updateActions() {'+update, context);
function apply(meeting) {
  context.selected = meeting;
  for (const node of Object.values(nodes)) node.classList.remove('next-highlight');
  context.updateActions();
}
const reviewed = {prepared:true, raw:true, cleaned:true, reviewed:true, notes:false, next_step:'請準備會議記錄'};
apply(reviewed);
assert.equal(nodes.handoffNotes.hidden, false);
assert.equal(nodes.handoffNotes.disabled, false);
assert.equal(nodes.handoffNotes.classList.contains('next-highlight'), true);
assert.equal(nodes.importNotes.classList.contains('next-highlight'), false);
apply({...reviewed, notes:true, next_step:'會議記錄已匯入'});
assert.equal(nodes.handoffNotes.hidden, false);
assert.equal(nodes.handoffNotes.disabled, false);
assert.equal(nodes.handoffNotes.classList.contains('next-highlight'), false);
assert.equal(nodes.importNotes.classList.contains('next-highlight'), false);
assert.equal(nodes.handoffClean.classList.contains('next-highlight'), false);
apply(reviewed);
assert.equal(nodes.handoffNotes.classList.contains('next-highlight'), true);
'''
        app = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js'
        result = subprocess.run([node, '-e', script, str(app)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reviewed_hints_use_service_next_step_in_web_and_mac(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        actions = source.split('function updateActions() {', 1)[1].split('async function choose(id) {', 1)[0]
        swift = (root / 'desktop' / 'MeetingDesk.swift').read_text(encoding='utf-8')
        self.assertIn('m.reviewed?m.next_step:', actions)
        self.assertIn('meeting.reviewed ? meeting.nextStep :', swift)

    def test_close_confirmation_uses_local_api(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertNotIn('pywebview.api', source)
        self.assertIn("api('/api/window/close',{})", source)
        self.assertIn("api('/api/window/cancel-close',{})", source)

    def test_process_progress_and_cancellation(self):
        folder = self.root / 'sample'
        folder.mkdir(parents=True)
        started = threading.Event()
        process_service = self.server.service_factory()
        factory_calls = []
        dispatched_services = []
        self.server.service_factory = lambda: factory_calls.append(process_service) or process_service

        def fake_dispatch(service, request, cancellation=None, progress=None):
            dispatched_services.append(service)
            progress({'message':'測試進度'})
            started.set()
            for _ in range(200):
                if cancellation.is_cancelled():
                    break
                threading.Event().wait(.01)
            cancellation.throw_if_cancelled('process')
            return {'meeting':{'id':str(folder)}}

        with patch('src.web_ui.server.dispatch', side_effect=fake_dispatch):
            status, raw = self.request('POST','/api/process',
                                       {'action':'process','folder':str(folder)},self.server.token)
            self.assertEqual(status,202)
            job_id = json.loads(raw)['id']
            self.assertTrue(started.wait(1))
            self.assertEqual(factory_calls, [process_service])
            self.assertEqual(dispatched_services, [process_service])
            status, raw = self.request('GET','/api/process/'+job_id,token=self.server.token)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(raw)['events'][0]['message'],'測試進度')
            status, _ = self.request('POST','/api/process/'+job_id+'/cancel',{},self.server.token)
            self.assertEqual(status,200)
            for _ in range(100):
                _, raw = self.request('GET','/api/process/'+job_id,token=self.server.token)
                result = json.loads(raw)
                if result['done']:
                    break
                threading.Event().wait(.01)
            self.assertTrue(result['done'])
            self.assertTrue(result['result']['cancelled'])

    def test_process_failure_returns_same_safe_message_as_state(self):
        folder = self.root / 'sample'
        folder.mkdir(parents=True)
        message = 'Windows 版 whisper-cli 無法接收中文提示詞；請改用純英文提示詞。'
        for error, expected in (
            (TranscriptionError(Stage.TRANSCRIBE, message, exit_code=2), message),
            (PermissionError('Access is denied: private transcript'),
             '處理未完成。請檢查音檔、模型與磁碟空間後重試。'),
        ):
            with self.subTest(error=type(error).__name__), \
                 patch('src.web_ui.server.dispatch', side_effect=error):
                status, raw = self.request('POST', '/api/process',
                                           {'action':'process','folder':str(folder)}, self.server.token)
                self.assertEqual(status, 202)
                job_id = json.loads(raw)['id']
                for _ in range(100):
                    _, raw = self.request('GET', '/api/process/'+job_id, token=self.server.token)
                    result = json.loads(raw)
                    if result['done']:
                        break
                    threading.Event().wait(.01)
                self.assertTrue(result['done'])
                self.assertEqual(result['result']['error'], expected)

    def test_packaged_log_records_process_and_request_reasons(self):
        folder = self.root / 'sample'
        folder.mkdir(parents=True)
        failure = TranscriptionError(Stage.TRANSCRIBE, '模型讀取失敗', exit_code=3,
                                     diagnostic='逐字稿秘密內容')
        with patch('src.web_ui.server.is_frozen', return_value=True), \
             patch('src.web_ui.server.dispatch', side_effect=failure), \
             self.assertLogs('meeting_desk.launch', level='ERROR') as logs:
            status, raw = self.request('POST', '/api/process',
                                       {'action':'process','folder':str(folder)}, self.server.token)
            self.assertEqual(status, 202)
            job_id = json.loads(raw)['id']
            for _ in range(100):
                _, raw = self.request('GET', '/api/process/'+job_id, token=self.server.token)
                if json.loads(raw)['done']:
                    break
                threading.Event().wait(.01)
            self.assertTrue(json.loads(raw)['done'])
            with patch('src.web_ui.server.show_in_folder',
                       side_effect=PermissionError('資料夾被鎖住')):
                status, _ = self.request('POST', '/api/open-logs', {}, self.server.token)
            self.assertEqual(status, 500)
        content = '\n'.join(logs.output)
        self.assertIn('轉錄失敗：TranscriptionError: [transcribe] 模型讀取失敗; exit=3', content)
        self.assertIn('請求失敗：PermissionError: 資料夾被鎖住', content)
        self.assertNotIn('逐字稿秘密內容', content)

    def test_packaged_log_records_startup_reason(self):
        from src.web_ui import __main__ as entry
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict('os.environ', {'WHISPER_SCRIPT_DATA_DIR':tmp}), \
             patch.object(entry, 'is_frozen', return_value=True), \
             patch.object(entry, '_configure_packaged_log'), \
             patch.object(entry, 'WebServer', side_effect=RuntimeError('啟動資源被鎖住')), \
             self.assertLogs('meeting_desk.launch', level='ERROR') as logs:
            with self.assertRaises(RuntimeError):
                entry.main([])
        self.assertIn('啟動失敗：RuntimeError: 啟動資源被鎖住', '\n'.join(logs.output))

    def test_frontend_uses_server_failure_message(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn("data.result.error||'處理未完成。請檢查音檔、模型與磁碟空間後重試。'", source)

    def test_no_shell_launch_or_shell_true_in_new_program(self):
        source = Path(__file__).resolve().parents[1] / 'src' / 'web_ui'
        for path in source.rglob('*'):
            if path.suffix not in {'.py','.js','.html','.css'}:
                continue
            value = path.read_text(encoding='utf-8')
            self.assertNotIn('shell=True',value)
            self.assertNotIn('bash',value.lower())
            if path.name != 'ui_control.py':
                self.assertNotIn('subprocess',value)

    def test_static_files_use_local_resources_and_page_dialogs(self):
        source = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        for path in source.iterdir():
            if path.suffix.lower() in {'.ico', '.png', '.svg'}:
                continue
            value = path.read_text(encoding='utf-8')
            for forbidden in ('prompt(', 'confirm(', 'alert(', 'http://', 'https://'):
                self.assertNotIn(forbidden, value, f'{path.name}: {forbidden}')
        html = (source / 'index.html').read_text(encoding='utf-8')
        self.assertIn('<dialog id="confirmDialog"', html)
        self.assertIn('id="jobsToggle"', html)
        self.assertIn('id="meetingSearch"', html)

    def test_handoff_dialog_keeps_instruction_visible_and_reports_copy_result(self):
        source = Path(__file__).resolve().parents[1] / 'src' / 'web_ui' / 'static'
        html = (source / 'index.html').read_text(encoding='utf-8')
        js = (source / 'app.js').read_text(encoding='utf-8')
        css = (source / 'style.css').read_text(encoding='utf-8')
        dialog = html.split('<dialog id="handoffDialog"', 1)[1].split('</dialog>', 1)[0]
        self.assertIn('id="handoffInstruction"', dialog)
        self.assertIn('readonly', dialog)
        self.assertIn('aria-label="複製指令"', dialog)
        self.assertIn('class="copy-icon"', dialog)
        self.assertIn('class="check-icon"', dialog)
        self.assertNotIn('再複製一次', dialog)
        self.assertNotIn('handoffManual', dialog)
        self.assertIn('await copyHandoffInstruction()', js)
        self.assertIn("$('handoffCopy').classList.add('copied')", js)
        self.assertIn("$('handoffInstruction').select()", js)
        self.assertIn('},1800)', js)
        self.assertIn('max-height:30vh', css)

    def test_webview_is_optional_only(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn('pywebview', (root / 'requirements-webview.txt').read_text(encoding="utf-8"))
        for path in [root / 'setup.py', *root.glob('requirements*.txt')]:
            if path.name == 'requirements-webview.txt':
                continue
            self.assertNotIn('pywebview', path.read_text(encoding='utf-8'))

    def test_app_window_uses_token_url_and_stops_server(self):
        from src.web_ui import __main__ as entry
        calls = []
        class FakeServer:
            url = 'http://127.0.0.1:7777/?token=temporary-session'
            def __init__(self, port=8765):
                calls.append(('server',port))
            def serve_forever(self):
                calls.append(('serve',))
            def shutdown(self):
                calls.append(('shutdown',))
            def server_close(self):
                calls.append(('close',))
        fake_webview = types.SimpleNamespace(
            create_window=lambda *args, **kwargs: calls.append(('window',args,kwargs)),
            start=lambda: calls.append(('start',)))
        console = io.TextIOWrapper(io.BytesIO(), encoding='cp1252')
        def windows_console():
            with patch('src.platform_support.is_windows', return_value=True):
                from src.platform_support import safe_console
                safe_console()
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'WHISPER_SCRIPT_DATA_DIR':tmp}), \
             patch.dict('sys.modules', {'webview':fake_webview}), \
             patch.object(entry, 'WebServer', FakeServer), \
             patch.object(entry, 'safe_console', windows_console), \
             patch('sys.stdout', console), \
             patch.object(entry.webbrowser, 'open') as browser:
            self.assertEqual(entry.main(['--app']), 0)
        self.assertEqual(console.errors, 'replace')
        browser.assert_not_called()
        window = next(item for item in calls if item[0] == 'window')
        self.assertEqual(window[1][:2], ('Meeting Desk', FakeServer.url))
        self.assertIn(('shutdown',), calls)
        self.assertIn(('close',), calls)
        self.assertLess(calls.index(('start',)), calls.index(('shutdown',)))

    def test_missing_webview_reports_traditional_chinese_error(self):
        from src.web_ui import __main__ as entry
        with patch.dict('sys.modules', {'webview':None}), \
             patch.object(entry, 'WebServer') as server, \
             patch('sys.stderr', new_callable=io.StringIO) as output:
            self.assertNotEqual(entry.main(['--app']), 0)
        server.assert_not_called()
        self.assertIn('requirements-webview.txt', output.getvalue())
        self.assertIn('瀏覽器模式', output.getvalue())

    def test_missing_empty_and_corrupt_audio_return_plain_http_errors(self):
        missing = Path(self.temp.name) / 'missing.wav'
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'inspect', 'path': str(missing)}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertIn('找不到檔案', result['error'])
        self.assertNotIn('請選擇 m4a', result['error'])

        empty = Path(self.temp.name) / 'empty.wav'
        empty.write_bytes(b'')
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'import', 'path': str(empty), 'title': '空白錄音',
                                    'meeting_time': '2026-05-06 14:30'}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertIn('空的', result['error'])
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))

        valid = Path(self.temp.name) / 'synthetic.wav'
        valid.write_bytes(minimal_wav_bytes())
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'inspect', 'path': str(valid)}, self.server.token)
        self.assertEqual(status, 200, raw)
        self.assertTrue(json.loads(raw)['ok'])

    def test_corrupt_audio_import_returns_http_400_when_ffprobe_is_available(self):
        if not shutil.which('ffprobe'):
            self.skipTest('ffprobe is unavailable')
        corrupt = Path(self.temp.name) / 'corrupt.wav'
        corrupt.write_bytes(b'not an audio file')
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'import', 'path': str(corrupt), 'title': '損壞錄音',
                                    'meeting_time': '2026-05-06 14:30'}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertIn('損壞', result['error'])
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))

    def test_import_cleaned_missing_path_returns_http_400(self):
        audio = Path(self.temp.name) / 'sample.wav'
        audio.write_bytes(minimal_wav_bytes())
        meeting = self.server.service_factory().import_audio(
            str(audio), '示範會議', '2026-05-06 14:30')['meeting']
        missing = Path(self.temp.name) / 'missing-cleaned.txt'
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'import_cleaned', 'folder': meeting['id'],
                                    'path': str(missing)}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertIn('找不到清洗稿', result['error'])
        self.assertNotIn('Errno', result['error'])
        self.assertNotIn('No such file', result['error'])
        directory = Path(self.temp.name) / 'cleaned-dir'
        directory.mkdir()
        status, raw = self.request('POST', '/api/action',
                                   {'action': 'import_cleaned', 'folder': meeting['id'],
                                    'path': str(directory)}, self.server.token)
        result = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertIn('資料夾', result['error'])
        self.assertNotIn('Errno', result['error'])


class FakeWindowEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler()


class FakeSize:
    def __init__(self, width, height):
        self.Width = width
        self.Height = height


class FakeController:
    def __init__(self):
        self.IsVisible = True
        self.notified = 0

    def NotifyParentWindowPositionChanged(self):
        self.notified += 1


class FakeWebViewControl:
    def __init__(self):
        self.Visible = True
        self.Width = 1200
        self.Height = 760
        self.Dock = 5
        self.visible_history = []
        self.size_history = []
        self.CoreWebView2Controller = FakeController()
        self.IsDisposed = False
        self.Invalidate_calls = 0
        self.Refresh_calls = 0
        self.Update_calls = 0

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name == 'Visible' and hasattr(self, 'visible_history'):
            self.visible_history.append(value)
        if name in {'Width', 'Height'} and hasattr(self, 'size_history'):
            self.size_history.append((getattr(self, 'Width', None), getattr(self, 'Height', None)))

    def Invalidate(self):
        self.Invalidate_calls += 1

    def Refresh(self):
        self.Refresh_calls += 1

    def Update(self):
        self.Update_calls += 1


class FakeNativeForm:
    def __init__(self, control):
        self.webview = control
        self.ClientSize = FakeSize(1200, 760)
        self.InvokeRequired = False
        self.IsDisposed = False
        self.layout_calls = 0

    def PerformLayout(self):
        self.layout_calls += 1


class WindowsWebViewLifecycleTests(unittest.TestCase):
    def _window(self):
        control = FakeWebViewControl()
        native = FakeNativeForm(control)
        window = types.SimpleNamespace(
            native=native,
            events=types.SimpleNamespace(
                minimized=FakeWindowEvent(),
                restored=FakeWindowEvent(),
                maximized=FakeWindowEvent(),
            ),
            run_js=Mock(),
        )
        return window, control, native

    def test_non_windows_does_not_bind_restore_handlers(self):
        from src.web_ui.windows_webview import bind_windows_webview_lifecycle
        window, _, _ = self._window()
        with patch('src.web_ui.windows_webview.is_windows', return_value=False):
            bind_windows_webview_lifecycle(window)
        self.assertEqual(window.events.minimized.handlers, [])
        self.assertEqual(window.events.restored.handlers, [])
        self.assertEqual(window.events.maximized.handlers, [])

    def test_minimize_hides_webview_and_restore_repaints(self):
        from src.web_ui import windows_webview
        window, control, native = self._window()
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            self.assertFalse(control.Visible)
            self.assertFalse(control.CoreWebView2Controller.IsVisible)
            window.events.restored.fire()
            self.assertTrue(control.Visible)
            self.assertTrue(control.CoreWebView2Controller.IsVisible)
            self.assertGreaterEqual(native.layout_calls, 1)
            self.assertGreaterEqual(control.Invalidate_calls, 1)
            window.run_js.assert_called_with("window.dispatchEvent(new Event('resize'));")
            self.assertEqual(control.Dock, 5)
            threading.Event().wait(0.05)
            self.assertTrue(control.Visible)
            self.assertGreaterEqual(control.CoreWebView2Controller.notified, 1)

    def test_repeated_minimize_restore_and_maximize_after_restore(self):
        from src.web_ui import windows_webview
        window, control, native = self._window()
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01):
            windows_webview.bind_windows_webview_lifecycle(window)
            for _ in range(3):
                window.events.minimized.fire()
                self.assertFalse(control.Visible)
                window.events.restored.fire()
                self.assertTrue(control.Visible)
            window.events.maximized.fire()
            self.assertTrue(control.Visible)
            self.assertTrue(control.CoreWebView2Controller.IsVisible)
            self.assertGreaterEqual(native.layout_calls, 3)
            threading.Event().wait(0.05)

    def test_restore_to_maximized_recovers_without_restored_event(self):
        from src.web_ui import windows_webview
        window, control, _ = self._window()
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.maximized.fire()
            self.assertTrue(control.Visible)
            self.assertTrue(control.CoreWebView2Controller.IsVisible)
            threading.Event().wait(0.05)

    def test_missing_native_webview_is_safe(self):
        from src.web_ui import windows_webview
        window = types.SimpleNamespace(
            native=None,
            events=types.SimpleNamespace(
                minimized=FakeWindowEvent(),
                restored=FakeWindowEvent(),
                maximized=FakeWindowEvent(),
            ),
        )
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.restored.fire()
            window.events.maximized.fire()
            threading.Event().wait(0.05)

    def test_serve_app_binds_windows_webview_lifecycle(self):
        from src.web_ui import __main__ as entry
        window = Mock()
        window.events.closing = FakeWindowEvent()
        server = Mock()
        server.url = 'http://127.0.0.1:7777/'
        webview = Mock()
        webview.create_window.return_value = window
        with patch.object(entry, 'bind_windows_webview_lifecycle') as bind:
            entry._serve_app(server, webview)
        bind.assert_called_once_with(window)

    def test_dock_style_none_falls_back_without_winforms(self):
        from src.web_ui.windows_webview import _dock_style_none
        self.assertIsNone(_dock_style_none())

    def test_pythonnet_dockstyle_none_is_used_and_bounds_refresh(self):
        from src.web_ui import windows_webview
        dock_none = object()
        dock_fill = object()

        class PythonNetDockControl(FakeWebViewControl):
            def __init__(self):
                self._dock_ready = False
                super().__init__()
                object.__setattr__(self, 'Dock', dock_fill)
                self._dock_ready = True

            def __setattr__(self, name, value):
                if name == 'Dock' and getattr(self, '_dock_ready', False) and isinstance(value, int):
                    raise TypeError('DockStyle expected')
                super().__setattr__(name, value)

        window, _, native = self._window()
        control = PythonNetDockControl()
        native.webview = control
        window.native = native
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01), \
             patch.object(windows_webview, '_dock_style_none', return_value=dock_none):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.restored.fire()
            self.assertTrue(control.Visible)
            self.assertIs(control.Dock, dock_fill)
            self.assertIn((1199, 760), control.size_history)
            self.assertGreaterEqual(control.Invalidate_calls, 1)
            self.assertGreaterEqual(control.CoreWebView2Controller.notified, 1)
            threading.Event().wait(0.05)

    def test_dock_toggle_failure_still_refreshes_bounds(self):
        from src.web_ui import windows_webview
        dock_none = object()

        class FailingDockControl(FakeWebViewControl):
            def __setattr__(self, name, value):
                if name == 'Dock' and hasattr(self, 'fail_dock') and self.fail_dock:
                    raise TypeError('DockStyle expected')
                super().__setattr__(name, value)

        window, _, native = self._window()
        control = FailingDockControl()
        control.fail_dock = True
        native.webview = control
        window.native = native
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.01), \
             patch.object(windows_webview, '_dock_style_none', return_value=dock_none):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.restored.fire()
            self.assertTrue(control.Visible)
            self.assertIn((1199, 760), control.size_history)
            self.assertGreaterEqual(control.Invalidate_calls, 1)
            self.assertGreaterEqual(control.CoreWebView2Controller.notified, 1)
            threading.Event().wait(0.05)

    def test_delayed_restore_skips_if_minimized_again(self):
        from src.web_ui import windows_webview
        window, control, _ = self._window()
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.12):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.restored.fire()
            self.assertTrue(control.Visible)
            window.events.minimized.fire()
            self.assertFalse(control.Visible)
            threading.Event().wait(0.2)
            self.assertFalse(control.Visible)
            self.assertFalse(control.CoreWebView2Controller.IsVisible)

    def test_delayed_restore_skips_if_form_or_control_disposed(self):
        from src.web_ui import windows_webview
        window, control, native = self._window()
        with patch.object(windows_webview, 'is_windows', return_value=True), \
             patch.object(windows_webview, '_RESTORE_REFRESH_DELAY_SEC', 0.12):
            windows_webview.bind_windows_webview_lifecycle(window)
            window.events.minimized.fire()
            window.events.restored.fire()
            invalidate_after_restore = control.Invalidate_calls
            native.IsDisposed = True
            control.IsDisposed = True
            threading.Event().wait(0.2)
            self.assertEqual(control.Invalidate_calls, invalidate_after_restore)


if __name__ == '__main__':
    unittest.main()

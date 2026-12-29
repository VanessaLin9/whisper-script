import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from src.common import OperationCancelled
from src.transcription.core import transcribe
from src.transcription.types import ArtifactKind, Stage, TranscribeRequest, TranscriptionError

from src import cuda_accelerator as cuda
from src.model_download import DownloadCancelled
from src.desktop.service import DesktopService


class CudaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.names = ['whisper-cli.exe', 'whisper.dll', 'ggml.dll', 'ggml-base.dll',
                      'ggml-cpu-a.dll', 'ggml-cuda.dll', 'cudart64_12.dll', 'cublas64_12.dll',
                      'cublasLt64_12.dll', 'nvrtc64_120_0.dll', 'nvrtc-builtins64_124.dll']
        self.spec = {'version': 'test', 'filename': 'cuda.zip', 'url': 'https://127.0.0.1/cuda.zip',
                     'files': ['whisper-cli.exe', 'whisper.dll', 'ggml.dll', 'ggml-base.dll',
                               'ggml-cpu-*.dll', 'ggml-cuda.dll', 'cudart64_12.dll', 'cublas64_12.dll',
                               'cublasLt64_12.dll', 'nvrtc64_120_0.dll', 'nvrtc-builtins64_124.dll'],
                     'max_unpacked_size': 10000}

    def archive(self, extra=None):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, 'w') as z:
            for name in self.names:
                z.writestr('Release/' + name, b'x')
            z.writestr('Release/other.exe', b'not extracted')
            if extra:
                z.writestr(extra, b'bad')
        return memory.getvalue()

    def downloader(self, content, *, size=None, digest=None):
        self.spec['size'] = len(content) if size is None else size
        self.spec['sha256'] = hashlib.sha256(content).hexdigest() if digest is None else digest
        manifest = {'download_hosts': ['127.0.0.1'], 'cuda_accelerator': self.spec}
        class Response(io.BytesIO):
            status = 200
            headers = {}
            def geturl(self): return 'https://127.0.0.1/cuda.zip'
        class Opener:
            def open(self, request, timeout=30):
                return Response(content)
        return cuda.CudaDownloader(manifest=manifest, folder=self.root, opener=Opener(),
                                   allow_test_http=True, disk_usage=lambda _: SimpleNamespace(free=999999))

    def test_detection(self):
        good = lambda *a, **kw: SimpleNamespace(returncode=0, stdout='GPU, 600.00')
        bad = lambda *a, **kw: SimpleNamespace(returncode=1, stdout='')
        broken = lambda _: (_ for _ in ()).throw(OSError())
        self.assertFalse(cuda.detect_nvidia(windows=False, run=good))
        self.assertTrue(cuda.detect_nvidia(windows=True, run=good, load=broken))
        self.assertFalse(cuda.detect_nvidia(windows=True, run=bad, load=broken))
        self.assertTrue(cuda.detect_nvidia(windows=True, run=bad, load=lambda _: object()))
        self.assertFalse(cuda.detect_nvidia(windows=True, run=lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()), load=broken))

    def test_download_extract_remove(self):
        worker = self.downloader(self.archive())
        target = worker.download()
        self.assertEqual(cuda.package_status(spec=self.spec, folder=target), '已安裝')
        self.assertFalse((target / 'other.exe').exists())
        self.assertFalse((self.root / 'cuda.zip').exists())
        (target / 'whisper.dll').write_bytes(b'broken')
        self.assertEqual(cuda.package_status(spec=self.spec, folder=target), '損毀')
        worker.remove()
        self.assertFalse(target.exists())
        with self.assertRaisesRegex(ValueError, '正在轉錄'):
            worker.remove(transcription_active=True)

    def test_cancelled_partial_is_reported_for_resume(self):
        worker = self.downloader(self.archive())
        (self.root / 'cuda.zip.part').write_bytes(b'partial')
        worker._set(status='cancelled')
        self.assertEqual(worker.snapshot()['partial_bytes'], 7)
        self.assertEqual(cuda.package_status(spec=self.spec, folder=self.root / 'test'), '未下載')

    def test_invalid_archives_and_hash(self):
        for name in ('../escape', '/absolute'):
            with self.subTest(name=name):
                worker = self.downloader(self.archive(name))
                with self.assertRaisesRegex(ValueError, '不安全'):
                    worker.download()
                self.assertFalse((self.root / 'test').exists())
        worker = self.downloader(self.archive(), digest='0'*64)
        with self.assertRaisesRegex(ValueError, '驗證'):
            worker.download()
        worker = self.downloader(self.archive(), size=1)
        with self.assertRaisesRegex(ValueError, '大小'):
            worker.download()

    def test_range_resume(self):
        content = self.archive()
        worker = self.downloader(content)
        cut = len(content) // 2
        part = self.root / 'cuda.zip.part'
        part.write_bytes(content[:cut])
        class Response(io.BytesIO):
            status = 206
            headers = {'Content-Range': f'bytes {cut}-{len(content)-1}/{len(content)}',
                       'Content-Length': str(len(content)-cut)}
            def geturl(self): return 'https://127.0.0.1/cuda.zip'
        class Opener:
            def open(self, request, timeout=30):
                self.range = request.get_header('Range')
                return Response(content[cut:])
        opener = Opener()
        worker.opener = opener
        target = worker.download()
        self.assertEqual(opener.range, f'bytes={cut}-')
        self.assertEqual(cuda.package_status(spec=self.spec, folder=target), '已安裝')

    def test_space_and_cancel(self):
        worker = self.downloader(self.archive())
        worker.disk_usage = lambda _: SimpleNamespace(free=0)
        with self.assertRaisesRegex(ValueError, '空間'):
            worker.download()
        worker.disk_usage = lambda _: SimpleNamespace(free=999999)
        worker.cancel_event.set()
        with self.assertRaises(DownloadCancelled):
            worker.download()

    def test_gpu_transcription_paths(self):
        audio = self.root / 'audio.wav'
        audio.write_bytes(b'audio')
        model = self.root / 'model.bin'
        model.write_bytes(b'model')
        cpu = self.root / 'cpu.exe'
        gpu = self.root / 'gpu.exe'
        cpu.write_bytes(b'cpu')
        gpu.write_bytes(b'gpu')
        out = self.root / 'out'
        request = TranscribeRequest(audio_path=audio, language='zh', model='small',
                                   model_path=model, whisper_cli=cpu, gpu_whisper_cli=gpu,
                                   threads=2, output_dir=out, stem='test',
                                   outputs=frozenset({ArtifactKind.TXT}), normalize=False)
        for mode, expected, calls in [
            ('gpu', 'GPU（NVIDIA CUDA）', ['gpu.exe']),
            ('device_only', 'CPU', ['gpu.exe']),
            ('silent', 'CPU', ['gpu.exe']),
            ('failure', 'GPU 失敗，已改用 CPU 完成', ['gpu.exe', 'cpu.exe']),
        ]:
            with self.subTest(mode=mode):
                for file in out.glob('*'):
                    file.unlink()
                seen = []
                def fake_run(**kwargs):
                    seen.append(kwargs['whisper_cli'].name)
                    if kwargs['whisper_cli'] == gpu and mode == 'failure':
                        raise TranscriptionError(Stage.TRANSCRIBE, 'GPU 失敗', exit_code=2,
                                                 diagnostic='sensitive transcript text')
                    if kwargs['whisper_cli'] == gpu and mode == 'gpu':
                        kwargs['on_stderr']('whisper_backend_init_gpu: using CUDA0 backend')
                    if kwargs['whisper_cli'] == gpu and mode == 'device_only':
                        kwargs['on_stderr']('ggml_cuda_init: found 1 CUDA devices')
                    Path(str(kwargs['output_base']) + '.txt').write_text('fixture', encoding='utf-8')
                with patch('src.transcription.core.is_windows', return_value=True), \
                     patch('src.transcription.core.run_whisper', side_effect=fake_run), \
                     (self.assertLogs('src.transcription.core', level='WARNING') if mode == 'device_only' else nullcontext()) as logs:
                    result = transcribe(request)
                self.assertEqual(result.backend, expected)
                self.assertEqual(seen, calls)
                if mode == 'device_only':
                    self.assertIn('本次結果標為 CPU', '\n'.join(logs.output))
        for file in out.glob('*'):
            file.unlink()
        seen = []
        def cancel_run(**kwargs):
            seen.append(kwargs['whisper_cli'].name)
            raise OperationCancelled(stage='transcribe')
        with patch('src.transcription.core.is_windows', return_value=True), \
             patch('src.transcription.core.run_whisper', side_effect=cancel_run):
            with self.assertRaises(OperationCancelled):
                transcribe(request)
        self.assertEqual(seen, ['gpu.exe'])
        with patch('src.cuda_accelerator.is_macos', return_value=False), \
             patch('src.cuda_accelerator.is_windows', return_value=False):
            self.assertEqual(cuda.selected_backend('auto', detected=True, status='已安裝'), 'cpu')

    def test_streamed_gpu_log_and_cpu_retry(self):
        audio = self.root / 'audio.wav'
        audio.write_bytes(b'audio')
        model = self.root / 'model.bin'
        model.write_bytes(b'model')
        gpu = self.root / 'gpu'
        cpu = self.root / 'cpu'
        def script(path, fail=False):
            path.write_text(
                '#!/usr/bin/env python3\n'
                'import pathlib,sys\n'
                'a=sys.argv\n'
                'base=a[a.index("--output-file")+1]\n'
                'print("private stdout fixture")\n'
                + ('print("CUDA error: device unavailable",file=sys.stderr)\nsys.exit(2)\n' if fail else
                   'print("whisper_backend_init_gpu: using CUDA0 backend",file=sys.stderr)\n'
                   'pathlib.Path(base+".txt").write_text("fixture")\n'),
                encoding='utf-8')
            path.chmod(0o755)
        script(gpu)
        script(cpu)
        out = self.root / 'out'
        request = TranscribeRequest(audio_path=audio, language='zh', model='small',
                                   model_path=model, whisper_cli=cpu, gpu_whisper_cli=gpu,
                                   threads=2, output_dir=out, stem='test',
                                   outputs=frozenset({ArtifactKind.TXT}), normalize=False)
        with patch('src.transcription.core.is_windows', return_value=True), \
             patch('src.transcription.whisper.is_windows', return_value=False):
            result = transcribe(request)
        self.assertEqual(result.backend, 'GPU（NVIDIA CUDA）')
        for path in out.glob('*'):
            path.unlink()
        script(gpu, fail=True)
        with patch('src.transcription.core.is_windows', return_value=True), \
             patch('src.transcription.whisper.is_windows', return_value=False):
            with self.assertLogs('src.transcription.core', level='WARNING') as logs:
                result = transcribe(request)
        self.assertEqual(result.backend, 'GPU 失敗，已改用 CPU 完成')
        self.assertNotIn('private stdout fixture', '\n'.join(logs.output))

    def test_environment_settings_and_ui_contract(self):
        with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
                                     'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
                                     'MEETING_RECORDS_DIR': str(self.root / 'meetings')}), \
             patch('src.desktop.service.detect_nvidia', return_value=True), \
             patch('src.desktop.service.package_status', return_value='未下載'):
            service = DesktopService(repo=self.root, settings={"output_root": str(self.root / "meetings")})
            environment = service.environment()
            self.assertTrue(environment['gpu']['detected'])
            self.assertEqual(environment['gpu']['package_status'], '未下載')
            self.assertTrue(environment['gpu']['offer'])
            settings = service.save_settings({'output_root': str(self.root / 'meetings'),
                                               'whisper_root': str(self.root),
                                               'model': 'small', 'threads': 0,
                                               'accelerator': 'cpu', 'gpu_offer_answered': True})
            self.assertEqual(settings['settings']['accelerator'], 'cpu')
            self.assertFalse(settings['gpu']['offer'])
        source = (Path(__file__).parents[1] / 'src/web_ui/static/app.js').read_text()
        self.assertIn('沒有顯卡加速，轉錄會明顯變慢', source)
        self.assertIn("'/api/gpu/start'", source)
        self.assertIn("'/api/gpu/remove'", source)
        self.assertIn("find(event=>event.status==='backend')", source)

    def test_environment_model_advice_by_detection(self):
        with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
                                     'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
                                     'MEETING_RECORDS_DIR': str(self.root / 'meetings')}), \
             patch('src.cuda_accelerator.is_macos', return_value=False), \
             patch('src.cuda_accelerator.is_windows', return_value=True), \
             patch('src.desktop.service.is_windows', return_value=True), \
             patch('src.desktop.service.is_macos', return_value=False), \
             patch('src.desktop.service.package_status', return_value='未下載'):
            service = DesktopService(repo=self.root, settings={'output_root': str(self.root / 'meetings')})
            with patch('src.desktop.service.detect_nvidia', return_value=True):
                environment = service.environment()
                self.assertEqual(environment['recommended_model'], 'medium')
                self.assertIn('下載套件', environment['advice'])
            with patch('src.desktop.service.detect_nvidia', return_value=False):
                environment = service.environment()
                self.assertEqual(environment['recommended_model'], 'small')
                self.assertIn('沒有偵測到 NVIDIA', environment['advice'])
                self.assertEqual(environment['gpu']['backend'], 'cpu')

        with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
                                     'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
                                     'MEETING_RECORDS_DIR': str(self.root / 'meetings')}), \
             patch('src.cuda_accelerator.is_macos', return_value=True), \
             patch('src.cuda_accelerator.is_windows', return_value=True), \
             patch('src.desktop.service.is_windows', return_value=True), \
             patch('src.desktop.service.is_macos', return_value=True), \
             patch('src.desktop.service.detect_nvidia', return_value=False), \
             patch('src.desktop.service.package_status', return_value='未下載'):
            service = DesktopService(repo=self.root, settings={'output_root': str(self.root / 'meetings')})
            environment = service.environment()
        self.assertIn('沒有偵測到 NVIDIA', environment['advice'])
        self.assertNotIn('Metal', environment['advice'])

    def test_mac_environment_backend_matches_metal_advice(self):
        with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
                                     'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
                                     'MEETING_RECORDS_DIR': str(self.root / 'meetings')}), \
             patch('src.cuda_accelerator.is_macos', return_value=True), \
             patch('src.cuda_accelerator.is_windows', return_value=False), \
             patch('src.desktop.service.is_windows', return_value=False), \
             patch('src.desktop.service.is_macos', return_value=True), \
             patch('src.desktop.service.detect_nvidia', return_value=False), \
             patch('src.desktop.service.package_status', return_value='未下載'):
            service = DesktopService(repo=self.root, settings={'output_root': str(self.root / 'meetings')})
            environment = service.environment()
        self.assertEqual(environment['gpu']['backend'], 'metal')
        self.assertIn('Metal', environment['advice'])
        self.assertNotIn('cpu', environment['gpu']['backend'])

    def test_linux_environment_uses_cpu_advice_not_metal(self):
        with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': str(self.root / 'config'),
                                     'WHISPER_SCRIPT_DATA_DIR': str(self.root / 'data'),
                                     'MEETING_RECORDS_DIR': str(self.root / 'meetings')}), \
             patch('src.cuda_accelerator.is_macos', return_value=False), \
             patch('src.cuda_accelerator.is_windows', return_value=False), \
             patch('src.desktop.service.is_windows', return_value=False), \
             patch('src.desktop.service.is_macos', return_value=False), \
             patch('src.desktop.service.detect_nvidia', return_value=False), \
             patch('src.desktop.service.package_status', return_value='未下載'):
            service = DesktopService(repo=self.root, settings={'output_root': str(self.root / 'meetings')})
            environment = service.environment()
        self.assertEqual(environment['gpu']['backend'], 'cpu')
        self.assertIn('Linux', environment['advice'])
        self.assertIn('CPU', environment['advice'])
        self.assertNotIn('Metal', environment['advice'])
        self.assertNotIn('Mac', environment['advice'])

    def test_selection_and_log(self):
        cuda._gpu_unavailable = False
        self.assertEqual(cuda.recommended_model(windows=True, detected=True), 'medium')
        self.assertEqual(cuda.recommended_model(windows=True, detected=False), 'small')
        self.assertEqual(cuda.recommended_model(windows=False, detected=False), 'medium')
        with patch('src.cuda_accelerator.is_macos', return_value=False), \
             patch('src.cuda_accelerator.is_windows', return_value=True):
            self.assertEqual(cuda.selected_backend('auto', detected=True, status='已安裝'), 'gpu')
            self.assertEqual(cuda.selected_backend('cpu', detected=True, status='已安裝'), 'cpu')
            self.assertEqual(cuda.selected_backend('auto', detected=True, status='未下載'), 'cpu')
        with patch('src.cuda_accelerator.is_macos', return_value=True), \
             patch('src.cuda_accelerator.is_windows', return_value=False):
            self.assertEqual(cuda.selected_backend('auto', detected=False, status='未下載'), 'metal')
            self.assertEqual(cuda.selected_backend('cpu', detected=True, status='已安裝'), 'metal')
            self.assertNotEqual(cuda.selected_backend('auto'), 'cpu')
        self.assertTrue(cuda.cuda_log_seen('whisper_backend_init_gpu: using CUDA0 backend'))
        self.assertFalse(cuda.cuda_log_seen('ggml_cuda_init: found 1 CUDA devices'))
        self.assertFalse(cuda.cuda_log_seen('whisper_backend_init_gpu: using CUDA backend'))
        self.assertFalse(cuda.cuda_log_seen('use gpu = 1'))
        self.assertEqual(cuda.safe_gpu_diagnostic('sensitive fixture\nggml_cuda_init: CUDA error\nother fixture'),
                         'ggml_cuda_init: CUDA error')


if __name__ == '__main__':
    unittest.main()

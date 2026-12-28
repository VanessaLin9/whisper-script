#!/usr/bin/env python3
"""離線驗證自動執行緒、轉錄進度與輸出隱私。"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.common import CancellationController, OperationCancelled
from src.transcription.core import transcription_progress_detail
from src.transcription import core as transcription_core
from src.transcription import TranscribeRequest, TranscriptionError, transcribe
from src.desktop.service import DesktopService
from src.platform_support import default_whisper_threads
from src.transcription.subprocess_runner import DefaultSubprocessRunner, StreamingSubprocessRunner
from src.transcription.whisper import build_whisper_command, parse_whisper_progress
from src.transcription.types import ArtifactKind


class ThreadsProgressTests(unittest.TestCase):
    def test_auto_threads_and_legacy_setting(self):
        for cores, expected in [(None, 1), (1, 1), (2, 1), (16, 8), (32, 8)]:
            with self.subTest(cores=cores), patch('src.platform_support.os.cpu_count', return_value=cores):
                self.assertEqual(default_whisper_threads(), expected)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {'WHISPER_SCRIPT_CONFIG_DIR': tmp, 'MEETING_RECORDS_DIR': tmp}):
                with patch('src.desktop.service.os.cpu_count', return_value=32):
                    service = DesktopService(repo=root, settings={'threads': 32, 'output_root': tmp})
                    self.assertEqual(service.settings['threads'], 0)
                    self.assertEqual(service.environment()['auto_threads'], 8)
                    self.assertEqual(DesktopService(repo=root, settings={'threads': 6, 'output_root': tmp}).settings['threads'], 6)
                    service.save_settings({'output_root': tmp, 'whisper_root': tmp, 'model': 'medium', 'threads': 0})
                    self.assertEqual(service.settings['threads'], 0)

    def test_progress_parser_and_flag(self):
        self.assertEqual(parse_whisper_progress('whisper_print_progress_callback: progress =  25%'), 25)
        for value in ('progress = 25%', 'whisper_print_progress_callback: progress = nope%',
                      'whisper_print_progress_callback: progress = 101%'):
            self.assertIsNone(parse_whisper_progress(value))
        command = build_whisper_command(whisper_cli=Path('whisper-cli'), model_path=Path('m'),
                                        audio_path=Path('a'), language='zh', threads=8,
                                        output_base=Path('out'), outputs=frozenset({ArtifactKind.TXT}))
        self.assertIn('-pp', command)
        self.assertEqual(transcription_progress_detail(0, 100), '轉錄中 0%')
        self.assertEqual(transcription_progress_detail(35, 0.2), '轉錄中 35%')
        self.assertIn('估計還要約', transcription_progress_detail(35, 120))
        self.assertIn('準備中', transcription_progress_detail(1, 75, gpu=True))
        self.assertNotIn('估計還要', transcription_progress_detail(30, 100, gpu=True))
        self.assertIn('估計還要', transcription_progress_detail(60, 120, gpu=True))
        self.assertNotIn('第一次使用 GPU', transcription_progress_detail(31, 5, gpu=True, first_gpu_use=False))

    def test_gpu_warmup_hint_only_before_first_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / 'audio.wav'
            model = root / 'model.bin'
            audio.write_bytes(b'audio')
            model.write_bytes(b'model')
            request = TranscribeRequest(audio_path=audio, language='zh', model='small',
                                        model_path=model, whisper_cli=Path(__file__).parent / 'fake_bin' / 'whisper-cli',
                                        gpu_whisper_cli=root / 'gpu-whisper-cli', threads=2,
                                        output_dir=root / 'first', stem='sample',
                                        outputs=frozenset({ArtifactKind.TXT}), normalize=False)
            def fake_whisper(**kwargs):
                kwargs['on_stderr']('CUDA backend ready')
                kwargs['on_stderr']('whisper_print_progress_callback: progress =  31%')
                Path(f"{kwargs['output_base']}.txt").write_text('測試稿', encoding='utf-8')
            with patch.object(transcription_core, '_gpu_warmed', False), \
                 patch.object(transcription_core, 'is_windows', return_value=True), \
                 patch('src.cuda_accelerator.cuda_log_seen', return_value=True), \
                 patch.object(transcription_core, 'run_whisper', side_effect=fake_whisper):
                first, second = [], []
                self.assertEqual(transcribe(request, on_progress=first.append).backend, 'GPU（NVIDIA CUDA）')
                self.assertEqual(transcribe(replace(request, output_dir=root / 'second'),
                                           on_progress=second.append).backend, 'GPU（NVIDIA CUDA）')
            self.assertTrue(any('第一次使用' in (event.detail or '') for event in first))
            self.assertFalse(any('第一次使用' in (event.detail or '') for event in second))

    def test_concurrent_pipes_progress_and_private_stdout(self):
        lines = []
        script = ("import sys,time\n"
                  "print('private fake segment', flush=True)\n"
                  "print('whisper_print_progress_callback: progress =  35%', file=sys.stderr, flush=True)\n"
                  "time.sleep(1.1)\n"
                  "print('whisper_print_progress_callback: progress =  70%', file=sys.stderr, flush=True)\n")
        sink = io.StringIO()
        runner = StreamingSubprocessRunner(sink=sink)
        result = runner.run([sys.executable, '-c', script], on_stderr=lines.append)
        self.assertEqual(result.returncode, 0)
        self.assertEqual([parse_whisper_progress(line) for line in lines], [35, 70])
        self.assertNotIn('private fake segment', sink.getvalue() + result.stderr)
        self.assertEqual(result.stdout, '')

    def test_cancel_while_both_pipes_active(self):
        controller = CancellationController()
        started = threading.Event()
        results = []
        script = ("import sys,time\n"
                  "print('ready', file=sys.stderr, flush=True)\n"
                  "while True:\n"
                  " print('private fake segment', flush=True)\n"
                  " print('whisper_print_progress_callback: progress =  35%', file=sys.stderr, flush=True)\n"
                  " time.sleep(.02)\n")
        def run():
            try:
                DefaultSubprocessRunner().run([sys.executable, '-c', script],
                                              cancellation=controller.token,
                                              on_stderr=lambda line: started.set())
            except BaseException as exc:
                results.append(exc)
        worker = threading.Thread(target=run)
        worker.start()
        self.assertTrue(started.wait(5))
        controller.cancel()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], OperationCancelled)
        self.assertNotIn('private fake segment', str(results[0]))

    def test_core_progress_and_failure_diagnostic_exclude_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / 'audio.wav'
            model = root / 'model.bin'
            audio.write_bytes(b'fake audio')
            model.write_bytes(b'fake model')
            request = TranscribeRequest(audio_path=audio, language='zh', model='small',
                                        model_path=model, whisper_cli=Path(__file__).parent / 'fake_bin' / 'whisper-cli',
                                        threads=2, output_dir=root / 'out', stem='sample',
                                        outputs=frozenset({ArtifactKind.TXT}), normalize=False)
            events = []
            with patch.dict(os.environ, {'FAKE_WHISPER_PROGRESS': '1', 'FAKE_WHISPER_DELAY': '0'}):
                transcribe(request, on_progress=events.append)
            details = [event.detail for event in events if event.status.value == 'progress']
            self.assertEqual(details, ['轉錄中 0%', '轉錄中 35%', '轉錄中 70%'])
            with patch.dict(os.environ, {'FAKE_WHISPER_PROGRESS': '1', 'FAIL_WHISPER': '1'}):
                with self.assertRaises(TranscriptionError) as caught:
                    transcribe(replace(request, output_dir=root / 'failure'), on_progress=events.append)
            self.assertNotIn('private fake segment', caught.exception.diagnostic or '')


if __name__ == '__main__':
    unittest.main()

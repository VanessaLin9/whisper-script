#!/usr/bin/env python3
"""離線驗證自動執行緒、轉錄進度與輸出隱私。"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.common import CancellationController, OperationCancelled
from src.transcription.core import transcription_progress_detail, transcription_progress_snapshot
from src.transcription import core as transcription_core
from src.transcription import TranscribeRequest, TranscriptionError, transcribe
from src.desktop.service import DesktopService, _transcription_progress_payload
from src.platform_support import default_whisper_threads
from src.transcription.subprocess_runner import DefaultSubprocessRunner, StreamingSubprocessRunner
from src.transcription.whisper import build_whisper_command, parse_whisper_progress
from src.transcription.types import ArtifactKind, ProgressEvent, ProgressStatus, Stage

REPO = Path(__file__).resolve().parents[1]
_REMAINING = re.compile(r'估計還要約 (\d+) 分鐘')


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

    def _assert_numeric_fields_match_text(self, detail, percent, remaining_minutes):
        self.assertIsInstance(percent, int)
        self.assertGreaterEqual(percent, 0)
        self.assertLessEqual(percent, 100)
        match = _REMAINING.search(detail or '')
        if match:
            self.assertEqual(remaining_minutes, int(match.group(1)))
            self.assertGreaterEqual(remaining_minutes, 1)
        else:
            self.assertIsNone(remaining_minutes)

    def _assert_event_omits_numeric_fields(self, event):
        self.assertIsNone(event.percent)
        self.assertIsNone(event.remaining_minutes)
        payload = _transcription_progress_payload(event)
        self.assertEqual(payload['message'], event.detail)
        self.assertNotIn('percent', payload)
        self.assertNotIn('remaining_minutes', payload)
        encoded = json.loads(json.dumps({'type': 'progress', **payload}, ensure_ascii=False))
        self.assertNotIn('percent', encoded)
        self.assertNotIn('remaining_minutes', encoded)

    def test_progress_snapshot_keeps_text_and_optional_numbers_together(self):
        self.assertEqual(ProgressEvent(Stage.NORMALIZE, ProgressStatus.STARTED).percent, None)
        cases = [
            (0, 100, False, True, '轉錄中 0%', 0, None),
            (35, 0.2, False, True, '轉錄中 35%', 35, None),
            (100, 120, False, True, '轉錄中 100%', 100, None),
            (1, 75, True, True, None, 1, None),
            (30, 100, True, True, None, 30, None),
        ]
        for percent, elapsed, gpu, first_gpu, expected_detail, expected_percent, expected_remaining in cases:
            with self.subTest(percent=percent, elapsed=elapsed, gpu=gpu):
                detail, remaining = transcription_progress_snapshot(
                    percent, elapsed, gpu=gpu, first_gpu_use=first_gpu)
                self.assertEqual(detail, transcription_progress_detail(
                    percent, elapsed, gpu=gpu, first_gpu_use=first_gpu))
                if expected_detail is not None:
                    self.assertEqual(detail, expected_detail)
                self.assertEqual(remaining, expected_remaining)
                self._assert_numeric_fields_match_text(detail, expected_percent, remaining)
        detail, remaining = transcription_progress_snapshot(35, 120)
        self.assertEqual(detail, transcription_progress_detail(35, 120))
        self.assertIn('估計還要約', detail)
        self._assert_numeric_fields_match_text(detail, 35, remaining)
        warmup, warmup_remaining = transcription_progress_snapshot(1, 75, gpu=True)
        self.assertIn('準備中', warmup)
        self.assertIsNone(warmup_remaining)
        later, later_remaining = transcription_progress_snapshot(60, 120, gpu=True)
        self.assertIn('估計還要', later)
        self._assert_numeric_fields_match_text(later, 60, later_remaining)

    def test_core_progress_events_include_percent_and_matching_remaining(self):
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
            clock = {'now': 50.0}

            def fake_monotonic():
                return clock['now']

            def fake_whisper(**kwargs):
                kwargs['on_stderr']('whisper_print_progress_callback: progress =   0%')
                clock['now'] = 170.0
                kwargs['on_stderr']('whisper_print_progress_callback: progress =  42%')
                kwargs['on_stderr']('whisper_print_progress_callback: progress = 100%')
                Path(f"{kwargs['output_base']}.txt").write_text('測試稿', encoding='utf-8')

            with patch.object(transcription_core.time, 'monotonic', side_effect=fake_monotonic), \
                 patch.object(transcription_core, 'run_whisper', side_effect=fake_whisper):
                transcribe(request, on_progress=events.append)

            progress_events = [event for event in events if event.status == ProgressStatus.PROGRESS]
            self.assertEqual([event.detail for event in progress_events],
                             ['轉錄中 0%', transcription_progress_detail(42, 120.0), '轉錄中 100%'])
            self.assertEqual([event.percent for event in progress_events], [0, 42, 100])
            self.assertIsNone(progress_events[0].remaining_minutes)
            self._assert_numeric_fields_match_text(
                progress_events[1].detail, progress_events[1].percent, progress_events[1].remaining_minutes)
            self.assertIsNotNone(progress_events[1].remaining_minutes)
            self.assertIsNone(progress_events[2].remaining_minutes)
            for event in events:
                if event.status != ProgressStatus.PROGRESS:
                    self._assert_event_omits_numeric_fields(event)

            payload = _transcription_progress_payload(progress_events[1])
            self.assertEqual(payload['percent'], 42)
            self.assertEqual(payload['remaining_minutes'], progress_events[1].remaining_minutes)
            zero = _transcription_progress_payload(progress_events[0])
            self.assertEqual(zero['percent'], 0)
            self.assertNotIn('remaining_minutes', zero)
            done = _transcription_progress_payload(progress_events[2])
            self.assertEqual(done['percent'], 100)
            self.assertNotIn('remaining_minutes', done)

    def test_gpu_warmup_progress_has_percent_without_remaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / 'audio.wav'
            model = root / 'model.bin'
            audio.write_bytes(b'audio')
            model.write_bytes(b'model')
            request = TranscribeRequest(audio_path=audio, language='zh', model='small',
                                        model_path=model, whisper_cli=Path(__file__).parent / 'fake_bin' / 'whisper-cli',
                                        gpu_whisper_cli=root / 'gpu-whisper-cli', threads=2,
                                        output_dir=root / 'out', stem='sample',
                                        outputs=frozenset({ArtifactKind.TXT}), normalize=False)

            def fake_whisper(**kwargs):
                kwargs['on_stderr']('CUDA backend ready')
                kwargs['on_stderr']('whisper_print_progress_callback: progress =   0%')
                kwargs['on_stderr']('whisper_print_progress_callback: progress =  31%')
                Path(f"{kwargs['output_base']}.txt").write_text('測試稿', encoding='utf-8')

            events = []
            with patch.object(transcription_core, '_gpu_warmed', False), \
                 patch.object(transcription_core, 'is_windows', return_value=True), \
                 patch('src.cuda_accelerator.cuda_log_seen', return_value=True), \
                 patch.object(transcription_core, 'run_whisper', side_effect=fake_whisper):
                transcribe(request, on_progress=events.append)
            warmup = [event for event in events if event.status == ProgressStatus.PROGRESS]
            self.assertTrue(any(event.detail == 'GPU 準備中；第一次使用約需 1 分鐘，請稍候' for event in warmup))
            numbered = [event for event in warmup if event.percent is not None]
            self.assertEqual([event.percent for event in numbered], [0, 31])
            for event in warmup:
                if event.percent is None:
                    self._assert_event_omits_numeric_fields(event)
                else:
                    self.assertIn('準備中', event.detail or '')
                    self.assertIsNone(event.remaining_minutes)
                    payload = _transcription_progress_payload(event)
                    self.assertEqual(payload['percent'], event.percent)
                    self.assertNotIn('remaining_minutes', payload)

    def test_cancel_and_failure_events_omit_numeric_progress(self):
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
            failed = []
            with patch.dict(os.environ, {'FAKE_WHISPER_PROGRESS': '1', 'FAIL_WHISPER': '1'}):
                with self.assertRaises(TranscriptionError):
                    transcribe(replace(request, output_dir=root / 'failure'), on_progress=failed.append)
            terminal = [event for event in failed if event.status in {ProgressStatus.FAILED, ProgressStatus.CANCELLED}]
            self.assertTrue(terminal)
            for event in failed:
                if event.status != ProgressStatus.PROGRESS:
                    self._assert_event_omits_numeric_fields(event)

            controller = CancellationController()
            cancelled = []

            def cancel_whisper(**kwargs):
                kwargs['on_stderr']('whisper_print_progress_callback: progress =  35%')
                controller.cancel()
                kwargs['cancellation'].throw_if_cancelled('transcribe')

            with patch.object(transcription_core, 'run_whisper', side_effect=cancel_whisper):
                with self.assertRaises(OperationCancelled):
                    transcribe(replace(request, output_dir=root / 'cancel'),
                               on_progress=cancelled.append, cancellation=controller.token)
            self.assertTrue(any(event.status == ProgressStatus.CANCELLED for event in cancelled))
            for event in cancelled:
                if event.status != ProgressStatus.PROGRESS:
                    self._assert_event_omits_numeric_fields(event)

    def test_desktop_process_keeps_optional_progress_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            repo = home / 'repo'
            repo.mkdir()
            whisper = home / 'whisper'
            (whisper / 'models').mkdir(parents=True)
            (whisper / 'models/ggml-small.bin').write_bytes(b'model')
            (whisper / 'models/ggml-medium.bin').write_bytes(b'model')
            (whisper / 'build/bin').mkdir(parents=True)
            (whisper / 'build/bin/whisper-cli').symlink_to(REPO / 'tests/fake_bin' / 'whisper-cli')
            env = {
                'WHISPER_SCRIPT_CONFIG_DIR': str(home / 'config'),
                'WHISPER_SCRIPT_DATA_DIR': str(home / 'data'),
                'PATH': str(REPO / 'tests/fake_bin') + os.pathsep + os.environ['PATH'],
                'FAKE_WHISPER_PROGRESS': '1',
                'FAKE_WHISPER_DELAY': '1.1',
            }
            audio = home / 'meeting.wav'
            audio.write_bytes(b'original audio')
            with patch.dict(os.environ, env):
                service = DesktopService(repo, {
                    'output_root': str(home / 'meetings'),
                    'whisper_root': str(whisper),
                    'model': 'small',
                    'language': 'zh',
                    'threads': 2,
                })
                folder = Path(service.import_audio(str(audio), '進度欄位測試', '2026-09-07 09:30')['meeting']['id'])
                events = []
                service.process(str(folder), progress=events.append)

            numbered = [event for event in events if 'percent' in event]
            self.assertEqual([event['percent'] for event in numbered], [0, 35, 70])
            self.assertEqual([event['message'].split('，', 1)[0] for event in numbered],
                             ['轉錄中 0%', '轉錄中 35%', '轉錄中 70%'])
            self.assertNotIn('remaining_minutes', numbered[0])
            self.assertTrue(any('remaining_minutes' in event for event in numbered))
            for event in numbered:
                self.assertEqual(event['stage'], 'transcribe')
                self.assertEqual(event['status'], 'progress')
                self._assert_numeric_fields_match_text(
                    event['message'], event['percent'], event.get('remaining_minutes'))
                encoded = json.loads(json.dumps({'type': 'progress', **event}, ensure_ascii=False))
                self.assertEqual(encoded['percent'], event['percent'])
                if 'remaining_minutes' not in event:
                    self.assertNotIn('remaining_minutes', encoded)
            others = [event for event in events if 'percent' not in event]
            self.assertTrue(any(event.get('status') == 'backend' for event in others))
            self.assertTrue(any(event.get('stage') == 'normalize' for event in others))
            self.assertTrue(any(event.get('stage') == 'preclean' for event in others))
            self.assertTrue(any(event.get('stage') == 'validate_input' for event in others))
            for event in others:
                self.assertNotIn('percent', event)
                self.assertNotIn('remaining_minutes', event)
                self.assertNotEqual(event.get('percent'), 0)
                encoded = json.dumps(event, ensure_ascii=False)
                self.assertNotIn('"percent"', encoded)
                self.assertNotIn('"remaining_minutes"', encoded)


if __name__ == '__main__':
    unittest.main()

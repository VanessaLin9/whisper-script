"""離線驗證 Windows whisper-cli 的 ANSI 路徑隔離。"""
from __future__ import annotations

import json
import errno
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.common import CancellationController, OperationCancelled
from src.transcription import ArtifactKind, Stage, TranscriptionError
from src.transcription.subprocess_runner import DefaultSubprocessRunner
from src.transcription.whisper import run_whisper
from src.web_ui.__main__ import _configure_packaged_log


class RecordingRunner:
    def __init__(self, *, cancel=False):
        self.calls = []
        self.cancel = cancel

    def run(self, command, *, cwd=None, cancellation=None, cancel_stage="transcribe"):
        self.calls.append((list(command), cwd))
        if self.cancel:
            raise OperationCancelled(stage=cancel_stage)
        return DefaultSubprocessRunner().run(command, cwd=cwd, cancellation=cancellation,
                                             cancel_stage=cancel_stage)


class WindowsWhisperPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / "中文會議" / "逐字稿"
        self.output.mkdir(parents=True)
        self.data = self.root / "local-data"
        self.audio = self.output / "罕見字😀_norm16k.wav"
        self.audio.write_bytes(b"audio")
        self.model = self.root / "中文模型" / "ggml.bin"
        self.model.parent.mkdir()
        self.model.write_bytes(b"model")
        self.cli = self.root / "中文使用者" / ("whisper-cli.cmd" if os.name == "nt" else "whisper-cli")
        self.cli.parent.mkdir()
        script = self.cli.with_suffix(".py") if os.name == "nt" else self.cli
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "a=sys.argv[1:]\n"
            "assert all(x.isascii() for x in a)\n"
            "assert Path(a[a.index('-f')+1]).is_file()\n"
            "assert Path(a[a.index('-m')+1]).is_file()\n"
            "Path(os.environ['WHISPER_TEST_LOG']).write_text(json.dumps({'argv':sys.argv,'cwd':os.getcwd()}), encoding='utf-8')\n"
            "if os.environ.get('WHISPER_TEST_FAIL'): sys.exit(2)\n"
            "base=Path(a[a.index('--output-file')+1])\n"
            "for ext in ('txt','srt','json'):\n"
            "    if '--output-'+ext in a: Path(str(base)+'.'+ext).write_text(ext)\n",
            encoding="ascii",
        )
        if os.name == "nt":
            self.cli.write_text('@"%WHISPER_TEST_PYTHON%" "%~dp0whisper-cli.py" %*\n', encoding="ascii")
        self.cli.chmod(0o755)
        self.log = self.root / "arguments.json"
        self.base = self.output / "中文逐字稿"

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, runner=None, prompt=None, cancellation=None):
        runner = runner or RecordingRunner()
        with patch("src.transcription.whisper.is_windows", return_value=True), \
             patch.dict(os.environ, {"WHISPER_TEST_LOG": str(self.log),
                                  "WHISPER_TEST_PYTHON": sys.executable,
                                  "WHISPER_SCRIPT_DATA_DIR": str(self.data)}):
            run_whisper(whisper_cli=self.cli, model_path=self.model, audio_path=self.audio,
                        language="zh", threads=2, output_base=self.base,
                        outputs=frozenset({ArtifactKind.TXT, ArtifactKind.SRT, ArtifactKind.JSON}),
                        runner=runner, cancellation=cancellation, prompt=prompt)
        return runner

    def assert_clean(self):
        self.assertEqual(list(self.output.glob(".whisper-work-*")), [])
        self.assertEqual(list((self.data / "transcription").glob(".whisper-work-*")), [])
        self.assertEqual(self.audio.read_bytes(), b"audio")
        self.assertEqual(self.model.read_bytes(), b"model")

    def test_hardlinks_and_unicode_output(self):
        runner = self.invoke()
        args, cwd = runner.calls[0]
        self.assertTrue(os.path.samefile(args[0], self.cli))
        self.assertTrue(all(arg.isascii() for arg in args[1:]))
        self.assertTrue(os.path.samefile(cwd.parent, self.data / "transcription"))
        self.assertEqual(args[args.index("-f") + 1], "input.wav")
        self.assertEqual(args[args.index("-m") + 1], "model.bin")
        self.assertEqual(args[args.index("--output-file") + 1], "out")
        logged_cwd = Path(json.loads(self.log.read_text(encoding="utf-8"))["cwd"])
        # run_whisper removes the work directory before returning; its parent still exists.
        self.assertTrue(os.path.samefile(logged_cwd.parent, cwd.parent))
        self.assertEqual(os.path.normcase(logged_cwd.name), os.path.normcase(cwd.name))
        for ext in ("txt", "srt", "json"):
            self.assertEqual(Path(f"{self.base}.{ext}").read_text(), ext)
        self.assert_clean()

    def test_short_path_when_model_link_fails(self):
        ascii_model = self.root / "short-model.bin"
        os.link(self.model, ascii_model)
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(dst).name == "model.bin":
                raise OSError("model link unavailable")
            return real_link(src, dst, *args, **kwargs)
        with patch("src.transcription.whisper.os.link", side_effect=link), \
             patch("src.transcription.whisper._windows_short_path", return_value=str(ascii_model)):
            runner = self.invoke()
        args = runner.calls[0][0]
        self.assertEqual(os.path.normcase(os.path.realpath(args[args.index("-m") + 1])),
                         os.path.normcase(os.path.realpath(ascii_model)))
        self.assert_clean()

    def test_ascii_model_path_when_link_fails(self):
        ascii_model = self.root / "model-plain.bin"
        ascii_model.write_bytes(b"model")
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(dst).name == "model.bin":
                raise OSError("model link unavailable")
            return real_link(src, dst, *args, **kwargs)
        with patch("src.transcription.whisper.os.link", side_effect=link), \
             patch("src.transcription.whisper._windows_short_path") as short_path:
            self.model = ascii_model
            runner = self.invoke()
        short_path.assert_not_called()
        args = runner.calls[0][0]
        self.assertEqual(os.path.normcase(os.path.realpath(args[args.index("-m") + 1])),
                         os.path.normcase(os.path.realpath(ascii_model)))
        self.assert_clean()

    def test_copy_when_links_and_short_path_unavailable(self):
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(dst).name in ("model.bin", "input.wav"):
                raise OSError("link unavailable")
            return real_link(src, dst, *args, **kwargs)
        with patch("src.transcription.whisper.os.link", side_effect=link), \
             patch("src.transcription.whisper._windows_short_path", return_value=str(self.model)):
            runner = self.invoke()
        self.assertEqual(runner.calls[0][0][runner.calls[0][0].index("-m") + 1], "model.bin")
        self.assert_clean()

    def test_failure_and_cancel_clean_work_directory(self):
        with patch.dict(os.environ, {"WHISPER_TEST_FAIL": "1"}):
            with self.assertRaises(TranscriptionError):
                self.invoke()
        self.assert_clean()
        cancellation = CancellationController()
        cancellation.cancel()
        with self.assertRaises(OperationCancelled):
            self.invoke(cancellation=cancellation.token)
        self.assert_clean()

    @unittest.skipIf(os.name == "nt", "POSIX fake_bin 使用 Bash")
    def test_fake_bin_success_failure_and_cancel(self):
        fake = Path(__file__).parent / "fake_bin" / "whisper-cli"
        shutil.copyfile(fake, self.cli)
        self.cli.chmod(0o755)
        runner = self.invoke()
        args, cwd = runner.calls[0]
        self.assertTrue(os.path.samefile(args[0], self.cli))
        self.assertTrue(all(arg.isascii() for arg in args[1:]))
        self.assertTrue(os.path.samefile(cwd.parent, self.data / "transcription"))
        for ext in ("txt", "srt", "json"):
            self.assertTrue(Path(f"{self.base}.{ext}").is_file())
        self.assert_clean()

        for ext in ("txt", "srt", "json"):
            Path(f"{self.base}.{ext}").unlink()
        with patch.dict(os.environ, {"FAIL_WHISPER": "1"}):
            with self.assertRaises(TranscriptionError) as ctx:
                self.invoke()
        self.assertIn("simulated whisper-cli failure", ctx.exception.diagnostic or "")
        self.assert_clean()

        with self.assertRaises(OperationCancelled):
            self.invoke(RecordingRunner(cancel=True))
        self.assert_clean()

    def test_existing_output_is_preserved(self):
        existing = Path(f"{self.base}.srt")
        existing.write_text("original")
        with self.assertRaises(TranscriptionError):
            self.invoke()
        self.assertEqual(existing.read_text(), "original")
        self.assertFalse(Path(f"{self.base}.json").exists())
        self.assert_clean()

    def test_cleanup_permission_error_keeps_successful_outputs(self):
        with patch("src.transcription.whisper.shutil.rmtree", side_effect=PermissionError("locked")), \
             self.assertLogs("src.transcription.whisper", level="WARNING") as logs:
            self.invoke()
        self.assertIn("PermissionError", logs.output[0])
        for ext in ("txt", "srt", "json"):
            self.assertTrue(Path(f"{self.base}.{ext}").is_file())

    def test_packaged_log_records_cleanup_reason_without_secret(self):
        launch = logging.getLogger("meeting_desk.launch")
        previous = list(launch.handlers)
        try:
            _configure_packaged_log(self.root)
            with patch("src.transcription.whisper.is_frozen", return_value=True), \
                 patch("src.transcription.whisper.shutil.rmtree",
                       side_effect=PermissionError("locked: api_key=example-secret")):
                self.invoke()
            for handler in launch.handlers:
                handler.flush()
            content = (self.root / "logs" / "meeting-desk.log").read_text(encoding="utf-8")
            self.assertIn("轉錄暫存清理失敗（PermissionError: locked: api_key=[已遮蔽]）", content)
            self.assertNotIn("example-secret", content)
        finally:
            for handler in launch.handlers:
                if handler not in previous:
                    launch.removeHandler(handler)
                    handler.close()

    def test_cross_volume_publication_copies_without_overwriting(self):
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(src).name.startswith("out."):
                raise OSError(errno.EXDEV, "different volume")
            return real_link(src, dst, *args, **kwargs)
        with patch("src.transcription.whisper.os.link", side_effect=link):
            self.invoke()
        self.assertEqual(Path(f"{self.base}.txt").read_text(), "txt")
        self.assert_clean()

    def test_cross_volume_conflict_rolls_back_new_outputs(self):
        existing = Path(f"{self.base}.srt")
        existing.write_text("original")
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(src).name.startswith("out."):
                raise OSError(errno.EXDEV, "different volume")
            return real_link(src, dst, *args, **kwargs)
        with patch("src.transcription.whisper.os.link", side_effect=link):
            with self.assertRaises(TranscriptionError):
                self.invoke()
        self.assertEqual(existing.read_text(), "original")
        self.assertFalse(Path(f"{self.base}.json").exists())
        self.assert_clean()

    def test_insufficient_space_for_model_copy(self):
        real_link = os.link
        def link(src, dst, *args, **kwargs):
            if Path(dst).name == "model.bin":
                raise OSError("link unavailable")
            return real_link(src, dst, *args, **kwargs)
        usage = shutil.disk_usage(self.root)
        with patch("src.transcription.whisper.os.link", side_effect=link), \
             patch("src.transcription.whisper._windows_short_path", return_value=str(self.model)), \
             patch("src.transcription.whisper.shutil.disk_usage",
                   return_value=type(usage)(usage.total, usage.used, 0)):
            with self.assertRaises(TranscriptionError) as ctx:
                self.invoke()
        self.assertIn("磁碟空間不足", ctx.exception.message)
        self.assert_clean()

    def test_non_ascii_prompt_is_rejected(self):
        with self.assertRaises(TranscriptionError) as ctx:
            self.invoke(prompt="中文提示詞")
        self.assertEqual(ctx.exception.stage, Stage.TRANSCRIBE)
        self.assertIn("無法接收中文提示詞", ctx.exception.message)
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()

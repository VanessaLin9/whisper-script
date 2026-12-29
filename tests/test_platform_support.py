"""平台相關層的離線單元測試。"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import src.platform_support as platform_support


class PlatformSupportTests(unittest.TestCase):
    def test_safe_console_replaces_unrepresentable_chinese_on_windows(self) -> None:
        for encoding in ("cp1252", "cp950"):
            with self.subTest(encoding=encoding):
                output = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
                error = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
                with patch.object(platform_support, "is_windows", return_value=True), \
                     patch.object(sys, "stdout", output), patch.object(sys, "stderr", error):
                    platform_support.safe_console()
                    print("繁體中文")
                    print("繁體中文", file=sys.stderr)
                self.assertEqual(output.errors, "replace")
                self.assertEqual(error.errors, "replace")
                self.assertEqual(output.encoding, "utf-8")
                self.assertEqual(error.encoding, "utf-8")
        with patch.object(platform_support, "is_windows", return_value=True), \
             patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            platform_support.safe_console()

    def test_windows_development_reads_existing_local_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=True), \
             patch.dict(os.environ, {"APPDATA": str(Path(tmp) / "roaming")}, clear=False):
            repo = Path(tmp) / "repo"
            self.assertEqual(platform_support.config_dir(repo), Path(tmp) / "roaming" / "WhisperScript")
            local = repo / ".local"
            local.mkdir(parents=True)
            (local / "desktop_settings.json").write_text("{}", encoding="utf-8")
            self.assertEqual(platform_support.config_dir(repo), local)

    def test_taipei_timezone_falls_back_when_iana_data_is_missing(self) -> None:
        with patch.object(platform_support, "ZoneInfo", side_effect=ZoneInfoNotFoundError("Asia/Taipei")):
            self.assertEqual(datetime(2026, 12, 2, tzinfo=platform_support.taipei_timezone()).utcoffset(), timedelta(hours=8))

    def test_local_timezone_matches_system_offset(self) -> None:
        import src.desktop.service as service
        self.assertEqual(
            datetime(2026, 12, 2, tzinfo=platform_support.local_timezone()).utcoffset(),
            datetime.now().astimezone().utcoffset(),
        )
        self.assertEqual(
            datetime(2026, 12, 2, tzinfo=service.recording_timezone()).utcoffset(),
            datetime.now().astimezone().utcoffset(),
        )

    def test_taipei_timezone_keeps_iana_when_available(self) -> None:
        try:
            ZoneInfo("Asia/Taipei")
        except ZoneInfoNotFoundError:
            self.skipTest("系統沒有 IANA 時區資料")
        self.assertIsInstance(platform_support.taipei_timezone(), ZoneInfo)

    def test_macos_defaults_keep_home_meeting_records_and_repo_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=False):
            repo = Path(tmp) / "repo"
            self.assertEqual(platform_support.default_meeting_root(), Path.home() / "MeetingRecords")
            self.assertEqual(platform_support.config_dir(repo), repo / ".local")
            self.assertEqual(platform_support.data_dir(repo), repo / ".local")

    def test_windows_defaults_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=True), patch.dict(
            os.environ,
            {"APPDATA": str(Path(tmp) / "roaming"), "LOCALAPPDATA": str(Path(tmp) / "local")},
            clear=False,
        ):
            repo = Path(tmp) / "repo"
            self.assertEqual(platform_support.config_dir(repo), Path(tmp) / "roaming" / "WhisperScript")
            self.assertEqual(platform_support.data_dir(repo), Path(tmp) / "local" / "WhisperScript")
            with patch.dict(os.environ, {"WHISPER_SCRIPT_CONFIG_DIR": "%USERPROFILE%/cfg", "WHISPER_SCRIPT_DATA_DIR": str(Path(tmp) / "data")}):
                self.assertEqual(platform_support.data_dir(repo), Path(tmp) / "data")
                self.assertEqual(platform_support.config_dir(repo), Path.home() / "cfg")

    def test_executable_order_and_windows_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=True):
            root = Path(tmp) / "whisper"
            release = root / "build" / "bin" / "Release" / "whisper-cli.exe"
            release.parent.mkdir(parents=True)
            release.write_bytes(b"fake")
            with patch.object(platform_support.shutil, "which", return_value=None):
                self.assertEqual(platform_support.find_executable("whisper-cli", whisper_root=root), release.resolve())
            explicit = Path(tmp) / "explicit.exe"
            explicit.write_bytes(b"fake")
            with patch.object(platform_support.shutil, "which", return_value=str(explicit)):
                self.assertEqual(platform_support.find_executable("whisper-cli", explicit=explicit, whisper_root=root), explicit.resolve())

    def test_executable_error_names_environment_variable(self) -> None:
        with patch.object(platform_support.shutil, "which", return_value=None):
            with self.assertRaisesRegex(FileNotFoundError, "FFPROBE"):
                platform_support.find_executable("ffprobe")

    def test_lock_release_and_busy_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".desktop.lock"
            with platform_support.file_lock(path):
                with self.assertRaisesRegex(ValueError, "另一個視窗"):
                    with platform_support.file_lock(path):
                        pass
            with platform_support.file_lock(path):
                pass

    def test_windows_lock_uses_msvcrt_and_releases(self) -> None:
        calls = []
        fake_msvcrt = types.SimpleNamespace(
            LK_NBLCK=1,
            LK_UNLCK=2,
            locking=lambda fd, mode, size: calls.append((fd, mode, size)),
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=True), patch.dict(
            sys.modules, {"msvcrt": fake_msvcrt}
        ):
            with platform_support.file_lock(Path(tmp) / ".desktop.lock"):
                self.assertEqual(calls[-1][1], fake_msvcrt.LK_NBLCK)
            self.assertEqual(calls[-1][1], fake_msvcrt.LK_UNLCK)

    def test_windows_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_support, "is_windows", return_value=True), patch.object(platform_support.subprocess, "run") as run:
            platform_support.copy_to_clipboard("中文")
            self.assertEqual(run.call_args.args[0], ["clip"])
            self.assertEqual(run.call_args.kwargs["input"], "中文".encode("utf-16le"))
            target = Path(tmp) / "a.txt"
            target.write_text("x", encoding="utf-8")
            run.return_value.returncode = 1  # explorer.exe commonly reports 1 after opening successfully.
            platform_support.show_in_folder(target)
            self.assertEqual(run.call_args.args[0][0], "explorer")
            self.assertIn("/select,", run.call_args.args[0][1])
            self.assertFalse(run.call_args.kwargs["check"])
            run.side_effect = FileNotFoundError("explorer missing")
            with self.assertRaises(FileNotFoundError):
                platform_support.show_in_folder(target)

    def test_default_transcription_backend_label_covers_three_platforms(self) -> None:
        with patch.object(platform_support, "is_windows", return_value=True), \
             patch.object(platform_support, "is_macos", return_value=False):
            self.assertEqual(platform_support.host_platform(), "windows")
            self.assertEqual(platform_support.default_transcription_backend_label(), "CPU")
        with patch.object(platform_support, "is_windows", return_value=False), \
             patch.object(platform_support, "is_macos", return_value=True):
            self.assertEqual(platform_support.host_platform(), "macos")
            self.assertEqual(platform_support.default_transcription_backend_label(), "Mac（Metal）")
        with patch.object(platform_support, "is_windows", return_value=False), \
             patch.object(platform_support, "is_macos", return_value=False):
            self.assertEqual(platform_support.host_platform(), "linux")
            self.assertEqual(platform_support.default_transcription_backend_label(), "Linux（CPU）")
        with patch.object(platform_support, "is_windows", return_value=True), \
             patch.object(platform_support, "is_macos", return_value=True):
            self.assertEqual(platform_support.host_platform(), "windows")
            self.assertEqual(platform_support.default_transcription_backend_label(), "CPU")


if __name__ == "__main__":
    unittest.main()

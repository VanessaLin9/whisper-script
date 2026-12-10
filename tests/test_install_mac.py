"""The installer is exercised in a disposable fake Mac environment only."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.mac_install_model import ensure_model


ROOT = Path(__file__).resolve().parents[1]


class MacInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "packaging").mkdir()
        (self.repo / "desktop").mkdir()
        (self.repo / "desktop/MeetingDesk.swift").write_text("fixture")
        (self.repo / "packaging/dependencies.json").write_text("{}")
        shutil.copy(ROOT / "scripts/install-mac.sh", self.repo / "scripts/install-mac.sh")
        (self.repo / "scripts/build-desktop.sh").write_text("#!/bin/bash\nexit 0\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.fake("uname", "echo Darwin")
        self.fake("xcode-select", '[[ "$1" == -p ]]')
        self.fake("xcrun", "exit 0")
        self.fake("ffmpeg", "exit 0")
        self.fake("cmake", "exit 0")
        self.fake("open", "exit 0")
        self.fake("python3", f'exec "{sys.executable}" "$@"')
        self.whisper = self.root / "whisper"
        self.whisper.mkdir()
        (self.whisper / "CMakeLists.txt").write_text("fixture")
        cli = self.whisper / "build/bin/whisper-cli"
        cli.parent.mkdir(parents=True)
        cli.write_text("#!/bin/sh\nexit 0\n")
        cli.chmod(0o755)
        self.env = {**os.environ, "PATH": str(self.bin) + ":" + os.environ["PATH"],
                    "HOME": str(self.root), "WHISPER_SCRIPT_CONFIG_DIR": str(self.root / "config"),
                    "WHISPER_SCRIPT_DATA_DIR": str(self.root / "data"),
                    "MEETING_RECORDS_DIR": str(self.root / "records")}

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def run_install(self, *args):
        return subprocess.run(["bash", str(self.repo / "scripts/install-mac.sh"),
                               "--repo", str(self.repo), "--whisper-root", str(self.whisper),
                               "--skip-model", "--no-open", *args], cwd=self.root,
                              env=self.env, text=True, capture_output=True)

    def test_dry_run_makes_no_changes(self):
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))
        result = self.run_install("--dry-run")
        after = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("RESULT: ok", result.stdout)
        self.assertEqual(before, after)

    def test_missing_clt_requires_user(self):
        self.fake("xcode-select", '[[ "$1" == --install ]]')
        result = self.run_install()
        self.assertEqual(result.returncode, 10)
        self.assertIn("RESULT: needs_user", result.stdout)
        self.assertIn("按「安裝」", result.stdout)

    def test_installed_rerun_and_preserves_env(self):
        venv = self.repo / ".venv/bin/python"
        venv.parent.mkdir(parents=True)
        venv.write_text("#!/bin/bash\n"
                        "if [[ \"$1\" == -c ]]; then exit 0; fi\n"
                        "echo '{\"type\":\"result\",\"ok\":true,\"status\":\"可以接上\",\"server_ok\":true,\"instruction\":\"設定 MCP 後呼叫 environment\"}'\n")
        venv.chmod(0o755)
        app = self.repo / ".local/Meeting Desk.app/Contents/MacOS/MeetingDesk"
        app.parent.mkdir(parents=True)
        app.write_text("#!/bin/sh\nexit 0\n")
        app.chmod(0o755)
        env = self.repo / ".env"
        env.write_text("PREFERRED_MODEL=small\n")
        settings = self.repo / ".local/desktop_settings.json"
        settings.write_text('{"model":"small"}')
        first = self.run_install()
        second = self.run_install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertIn("RESULT: ok", first.stdout)
        self.assertEqual(env.read_text(), "PREFERRED_MODEL=small\n")
        self.assertEqual(settings.read_text(), '{"model":"small"}')

    def test_non_macos_exits_in_plain_language(self):
        self.fake("uname", "echo Linux")
        result = self.run_install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("只適用 macOS", result.stdout)
        self.assertIn("RESULT: failed", result.stdout)


class ModelInstallTests(unittest.TestCase):
    def test_verified_model_is_skipped_on_rerun(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            target = folder / "ggml-medium.bin"
            target.write_bytes(b"right")
            manifest = {"models": {"medium": {"filename": target.name, "size": 5,
                       "sha256": hashlib.sha256(b"right").hexdigest(), "url": "https://huggingface.co/example"}},
                        "download_hosts": ["huggingface.co"]}
            with patch("src.mac_install_model.dependencies", return_value=manifest):
                first = ensure_model("medium", folder)
                second = ensure_model("medium", folder)
            self.assertEqual(first, second)
            self.assertIn("略過", first)
            self.assertEqual(target.read_bytes(), b"right")

    def test_wrong_sha_removes_model(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            target = folder / "ggml-medium.bin"
            target.write_bytes(b"wrong")
            manifest = {"models": {"medium": {"filename": target.name, "size": 5,
                       "sha256": hashlib.sha256(b"right").hexdigest(), "url": "https://huggingface.co/example"}},
                        "download_hosts": ["huggingface.co"]}
            with patch("src.mac_install_model.dependencies", return_value=manifest):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    ensure_model("medium", folder)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()

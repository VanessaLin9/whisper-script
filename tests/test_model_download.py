"""模型下載與首次設定的隔離測試。"""
import hashlib
import http.server
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

from src.model_download import ModelDownloader, allowed_url, verified_model, verify_file, download_context, validate_manifest
from src.web_ui.server import wizard_needed

PAYLOAD = b"sample model content" * 100


class InMemoryDownloadTests(unittest.TestCase):
    def test_atomic_download_without_socket(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = {"download_hosts": ["huggingface.co"], "models": {"small": {
                "filename": "ggml-small.bin", "size": len(PAYLOAD),
                "sha256": hashlib.sha256(PAYLOAD).hexdigest(), "url": "https://huggingface.co/model"}}}
            class Response(io.BytesIO):
                status = 200
                headers = {"Content-Length": str(len(PAYLOAD))}
                def geturl(self):
                    return "https://huggingface.co/model"
            class Opener:
                def open(self, _request, timeout):
                    return Response(PAYLOAD)
            downloader = ModelDownloader(manifest=manifest, folder=Path(temp), opener=Opener())
            path = downloader.download("small")
            self.assertEqual(path.read_bytes(), PAYLOAD)
            self.assertTrue(verified_model("small", manifest=manifest, folder=Path(temp)))
            self.assertFalse((Path(temp) / "ggml-small.bin.part").exists())


class Handler(http.server.BaseHTTPRequestHandler):
    mode = "normal"
    ranges = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/file")
            self.end_headers()
            return
        if self.path.startswith("/bad-redirect/"):
            self.send_response(302)
            self.send_header("Location", "https://example.invalid/file")
            self.end_headers()
            return
        range_header = self.headers.get("Range")
        self.ranges.append(range_header)
        start = int(range_header.split("=")[1].split("-")[0]) if range_header and self.mode != "ignore-range" else 0
        if self.mode == "short":
            body = PAYLOAD[:-1]
        elif self.mode == "disconnect":
            body = PAYLOAD[start:start + 15]
        else:
            body = PAYLOAD[start:]
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD)-1}/{len(PAYLOAD)}")
        if self.mode != "disconnect":
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "models"
        self.manifest = {"download_hosts": ["huggingface.co"], "models": {"small": {
            "filename": "ggml-small.bin", "size": len(PAYLOAD), "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
            "url": "https://huggingface.co/model"}}}
        Handler.mode = "normal"
        Handler.ranges = []
        try:
            self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.skipTest("sandbox 不允許本機 loopback socket")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def downloader(self, suffix="file", **kwargs):
        return ModelDownloader(manifest=self.manifest, folder=self.folder,
                               base_url=self.url + ("" if suffix == "file" else "/" + suffix), allow_test_http=True, **kwargs)

    def test_success_atomic_and_checksum(self):
        downloader = self.downloader()
        path = downloader.download("small")
        self.assertEqual(path.read_bytes(), PAYLOAD)
        self.assertFalse(path.with_name(path.name + ".part").exists())

    def test_checksum_failure_removes_part(self):
        self.manifest["models"]["small"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "驗證失敗"):
            self.downloader().download("small")
        self.assertFalse((self.folder / "ggml-small.bin").exists())
        self.assertFalse((self.folder / "ggml-small.bin.part").exists())

    def test_resume_and_ignored_range(self):
        self.folder.mkdir()
        part = self.folder / "ggml-small.bin.part"
        part.write_bytes(PAYLOAD[:20])
        self.downloader().download("small")
        self.assertEqual(Handler.ranges[-1], "bytes=20-")
        part.write_bytes(PAYLOAD[:20])
        Handler.mode = "ignore-range"
        self.downloader().download("small")
        self.assertEqual((self.folder / "ggml-small.bin").read_bytes(), PAYLOAD)

    def test_disconnect_then_resume(self):
        Handler.mode = "disconnect"
        with self.assertRaisesRegex(ValueError, "網路連線中斷"):
            self.downloader().download("small")
        self.assertFalse((self.folder / "ggml-small.bin").exists())
        self.assertTrue((self.folder / "ggml-small.bin.part").exists())
        Handler.mode = "normal"
        self.downloader().download("small")
        self.assertEqual((self.folder / "ggml-small.bin").read_bytes(), PAYLOAD)

    def test_size_and_space(self):
        Handler.mode = "short"
        with self.assertRaisesRegex(ValueError, "大小"):
            self.downloader().download("small")
        self.assertFalse((self.folder / "ggml-small.bin.part").exists())
        with self.assertRaisesRegex(ValueError, "還差"):
            self.downloader(disk_usage=lambda _: SimpleNamespace(free=0)).download("small")

    def test_cancel_has_no_final_file(self):
        downloader = self.downloader()
        downloader.cancel()
        with self.assertRaises(Exception):
            downloader.download("small")
        self.assertFalse((self.folder / "ggml-small.bin").exists())

    def test_cancel_is_idempotent_and_keeps_partial_bytes(self):
        started = threading.Event()

        class SlowResponse(io.BytesIO):
            status = 200
            headers = {"Content-Length": str(len(PAYLOAD))}
            def geturl(self):
                return "https://huggingface.co/model"
            def read(self, size=-1):
                started.set()
                time.sleep(0.03)
                limit = 20 if size is None or size < 0 else min(size, 20)
                return super().read(limit)

        class SlowOpener:
            def open(self, _request, timeout):
                return SlowResponse(PAYLOAD)

        manifest = {"download_hosts": ["huggingface.co"], "models": {"small": {
            "filename": "ggml-small.bin", "size": len(PAYLOAD),
            "sha256": hashlib.sha256(PAYLOAD).hexdigest(), "url": "https://huggingface.co/model"}}}
        self.folder.mkdir()
        part = self.folder / "ggml-small.bin.part"
        downloader = ModelDownloader(manifest=manifest, folder=self.folder, opener=SlowOpener())
        downloader.start("small")
        self.assertTrue(started.wait(2))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and downloader.snapshot().get("downloaded", 0) <= 0:
            time.sleep(0.02)
        self.assertGreater(downloader.snapshot()["downloaded"], 0)
        first = downloader.cancel()
        self.assertIn(first["status"], {"downloading", "cancelled"})
        downloader.thread.join(3)
        cancelled = downloader.snapshot()
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertGreater(cancelled["downloaded"], 0)
        self.assertEqual(cancelled["partial_bytes"], part.stat().st_size)
        self.assertEqual(cancelled["downloaded"], part.stat().st_size)
        self.assertTrue(part.exists())
        self.assertFalse((self.folder / "ggml-small.bin").exists())
        second = downloader.cancel()
        self.assertEqual(second["status"], "cancelled")
        self.assertEqual(second["downloaded"], cancelled["downloaded"])
        self.assertEqual(second["error"], "已取消下載。可以稍後續傳。")

    def test_resume_after_cancel_completes(self):
        self.folder.mkdir()
        part = self.folder / "ggml-small.bin.part"
        part.write_bytes(PAYLOAD[:25])
        downloader = self.downloader()
        downloader._set(status="cancelled", model="small", downloaded=25, total=len(PAYLOAD),
                        error="已取消下載。可以稍後續傳。")
        snapshot = downloader.snapshot()
        self.assertEqual(snapshot["downloaded"], 25)
        self.assertEqual(snapshot["partial_bytes"], 25)
        downloader.start("small")
        downloader.thread.join(3)
        self.assertEqual(downloader.snapshot()["status"], "completed")
        self.assertEqual((self.folder / "ggml-small.bin").read_bytes(), PAYLOAD)
        self.assertEqual(Handler.ranges[-1], "bytes=25-")

    def test_reloaded_snapshot_reports_part_file_size(self):
        self.folder.mkdir()
        (self.folder / "ggml-small.bin.part").write_bytes(PAYLOAD[:18])
        downloader = self.downloader()
        snapshot = downloader.snapshot()
        self.assertEqual(snapshot["status"], "idle")
        self.assertEqual(snapshot["partial_bytes"], 18)
        self.assertEqual(snapshot["downloaded"], 18)
        self.assertEqual(snapshot["model"], "small")
        self.assertEqual(snapshot["total"], len(PAYLOAD))

    def test_cancel_without_active_thread_marks_stale_download_cancelled(self):
        downloader = self.downloader()
        downloader._set(status="downloading", model="small", downloaded=12, total=len(PAYLOAD))
        snapshot = downloader.cancel()
        self.assertEqual(snapshot["status"], "cancelled")
        again = downloader.cancel()
        self.assertEqual(again["status"], "cancelled")

    def test_https_and_redirect_rules(self):
        self.assertFalse(allowed_url("http://huggingface.co/file", ["huggingface.co"]))
        self.assertTrue(allowed_url("https://cdn-lfs-us-1.hf.co/file", ["*.hf.co"]))
        self.assertFalse(allowed_url("https://evil-hf.co/file", ["*.hf.co"]))
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ModelDownloader(manifest=self.manifest, folder=self.folder, base_url=self.url).download("small")
        with self.assertRaisesRegex(ValueError, "未允許"):
            ModelDownloader(manifest=self.manifest, folder=self.folder,
                            base_url=self.url + "/bad-redirect", allow_test_http=True).download("small")
        path = self.downloader("redirect").download("small")
        self.assertEqual(path.read_bytes(), PAYLOAD)


class WizardTests(unittest.TestCase):
    def test_frozen_and_dev_decisions(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = Path(temp) / "settings.json"
            root = Path(temp) / "whisper"
            service = SimpleNamespace(settings_path=settings, settings={"whisper_root": str(root), "model": "medium"})
            with patch("src.web_ui.server.is_frozen", return_value=False), patch.dict(os.environ, {"MEETING_DESK_FORCE_WIZARD": ""}):
                self.assertFalse(wizard_needed(service))
            with patch("src.web_ui.server.is_frozen", return_value=True), patch.dict(os.environ, {"MEETING_DESK_FORCE_WIZARD": ""}):
                self.assertTrue(wizard_needed(service))
                settings.write_text("{}", encoding="utf-8")
                self.assertTrue(wizard_needed(service))
                (root / "models").mkdir(parents=True)
                (root / "models" / "ggml-medium.bin").write_bytes(b"ok")
                with patch("src.web_ui.server.verified_model", return_value=True):
                    self.assertFalse(wizard_needed(service))
            with patch("src.web_ui.server.is_frozen", return_value=False), patch.dict(os.environ, {"MEETING_DESK_FORCE_WIZARD": "1"}):
                self.assertTrue(wizard_needed(service))


class VerificationTests(unittest.TestCase):
    def test_record_invalidates_on_size_and_mtime_change(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            manifest = {"models": {"small": {"filename": "ggml-small.bin", "size": len(PAYLOAD),
                                     "sha256": hashlib.sha256(PAYLOAD).hexdigest()}}}
            path = folder / "ggml-small.bin"
            path.write_bytes(PAYLOAD)
            self.assertFalse(verified_model("small", manifest=manifest, folder=folder))
            self.assertTrue(verify_file("small", manifest=manifest, folder=folder))
            with patch("src.model_download.hashlib.sha256", side_effect=AssertionError("unexpected hash")):
                self.assertTrue(verified_model("small", manifest=manifest, folder=folder))
            path.write_bytes(PAYLOAD + b"x")
            self.assertFalse(verified_model("small", manifest=manifest, folder=folder))
            path.write_bytes(PAYLOAD)
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1000000))
            self.assertFalse(verified_model("small", manifest=manifest, folder=folder))
            self.assertTrue(verify_file("small", manifest=manifest, folder=folder))

    def test_manifest_rejects_unsafe_urls_and_paths(self):
        for url in ("http://huggingface.co/model", "https://evil.example/model",
                    "https://huggingface.co.evil.example/model"):
            manifest = {"download_hosts": ["huggingface.co"], "models": {"small": {
                "filename": "ggml-small.bin", "url": url}}}
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                validate_manifest(manifest)
        manifest["models"]["small"].update(filename="../escape", url="https://huggingface.co/model")
        with self.assertRaisesRegex(ValueError, "檔名"):
            validate_manifest(manifest)

    def test_macos_frozen_certificate_fallback(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch("src.model_download.is_frozen", return_value=True), \
             patch("src.model_download.sys.platform", "darwin"), \
             patch("src.model_download.ssl.get_default_verify_paths", return_value=SimpleNamespace(cafile=None, capath=None)), \
             patch("src.model_download.subprocess.run", return_value=SimpleNamespace(stdout=b"-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----")) as run, \
             patch("src.model_download.ssl.create_default_context", return_value=object()) as context:
            download_context(Path(temp) / "models")
            run.assert_called_once()
            self.assertTrue((Path(temp) / "system-roots.pem").exists())
            self.assertEqual(context.call_args.kwargs["cafile"], str(Path(temp) / "system-roots.pem"))

    def test_certificate_failure_and_default_context(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch("src.model_download.is_frozen", return_value=True), \
             patch("src.model_download.sys.platform", "darwin"), \
             patch("src.model_download.ssl.get_default_verify_paths", return_value=SimpleNamespace(cafile=None, capath=None)), \
             patch("src.model_download.subprocess.run", side_effect=OSError("no security")):
            with self.assertRaisesRegex(ValueError, "手動下載"):
                download_context(Path(temp) / "models")
        with patch("src.model_download.is_frozen", return_value=False), \
             patch("src.model_download.ssl.create_default_context") as context:
            download_context(Path(temp) / "models")
            context.assert_called_once_with()

    def test_frozen_macos_with_existing_cafile_uses_default_context(self):
        with tempfile.TemporaryDirectory() as temp:
            cafile = Path(temp) / "cert.pem"
            cafile.write_text("fixture", encoding="utf-8")
            with patch("src.model_download.is_frozen", return_value=True), \
                 patch("src.model_download.sys.platform", "darwin"), \
                 patch("src.model_download.ssl.get_default_verify_paths",
                       return_value=SimpleNamespace(cafile=str(cafile), capath=None)), \
                 patch("src.model_download.subprocess.run") as security, \
                 patch("src.model_download.ssl.create_default_context") as context:
                download_context(Path(temp) / "models")
                context.assert_called_once_with()
                security.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Loopback-only HTTP adapter for the existing DesktopService action registry."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.parse import unquote

from src.common.cancellation import CancellationController, OperationCancelled
from src.common.error_log import exception_log_summary
from src.desktop.service import AUDIO_EXTENSIONS, DesktopService, dispatch, public_error, transcription_error_message
from src.platform_support import data_dir, documents_dir, show_in_folder, is_frozen, is_macos, is_windows
from src.model_download import ModelDownloader, dependencies, model_path, model_folder, verified_model, verification_path
from src.cuda_accelerator import CudaDownloader, detect_nvidia, package_status, recommended_model
from .ui_control import clear_session, take_pending, valid_section, write_session

STATIC = Path(__file__).with_name("static")
FILES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/style.css": ("style.css", "text/css; charset=utf-8"),
         "/agent-guide.html": ("agent-guide.html", "text/html; charset=utf-8"),
         "/favicon.ico": ("favicon.ico", "image/x-icon")}
MAX_BODY = 16 * 1024 * 1024


def wizard_needed(service: DesktopService) -> bool:
    if os.getenv("MEETING_DESK_FORCE_WIZARD") == "1":
        return True
    if not is_frozen():
        return False
    if not service.settings_path.is_file():
        return True
    root = Path(service.settings["whisper_root"]).expanduser()
    return not verified_model(service.settings["model"])


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int = 8765,
                 service_factory: Callable[[], DesktopService] = DesktopService):
        super().__init__(("127.0.0.1", port), RequestHandler)
        self.token = secrets.token_urlsafe(32)
        self.service_factory = service_factory
        self.process_lock = threading.Lock()
        self.processes: dict[str, dict] = {}
        self.uploads: dict[str, dict] = {}
        self.window_controls: dict[str, Callable] | None = None
        self.last_ui_seen = time.monotonic()
        self.downloader = ModelDownloader()
        self.cuda_downloader = CudaDownloader()
        self.reveal_lock = threading.Lock()
        self.reveal_request: dict | None = None
        write_session(self.server_port, self.token)
        pending = take_pending()
        if pending:
            self.queue_reveal(pending)

    def server_close(self):
        for path in getattr(self, "uploads", {}):
            Path(path).unlink(missing_ok=True)
        if hasattr(self, "token") and hasattr(self, "server_port"):
            clear_session(self.server_port, self.token)
        super().server_close()

    def queue_reveal(self, section: str) -> dict:
        section = valid_section(section)
        service = self.service_factory()
        environment = service.environment()
        gpu = environment["gpu"]
        snapshot = self.cuda_downloader.snapshot()
        downloading = snapshot.get("status") in {"downloading", "extracting"}
        gpu_state = {"detected": gpu["detected"], "package_status": gpu["package_status"],
                     "downloading": downloading, "download_status": snapshot.get("status")}
        if section == "gpu":
            if downloading:
                message, highlight = "GPU 加速套件正在下載，請看亮起來的進度。", "gpuProgress"
            elif is_windows():
                if not gpu["detected"]:
                    message, highlight = "沒有偵測到 NVIDIA 顯卡，建議使用 small 模型，不必下載 GPU 套件。", "gpuSection"
                elif gpu["package_status"] == "已安裝":
                    message, highlight = "GPU 加速套件已就緒，可以開始轉錄。", "gpuSection"
                elif gpu["package_status"] == "損毀":
                    message, highlight = "GPU 加速套件損毀，請先按亮起來的「移除套件」，再由你決定是否重新下載。", "removeGpu"
                else:
                    message, highlight = "請在環境與設定按亮起來的「下載套件」，下載 GPU 加速套件（約 736 MB）。", "downloadGpu"
            elif is_macos():
                message, highlight = "Mac 會自動使用 Metal，建議使用 medium 模型，不必下載 GPU 套件。", "model"
            else:
                message, highlight = "這台 Linux 電腦使用 CPU 轉錄，建議使用 medium 模型，不必下載 GPU 套件。", "model"
        elif section == "model":
            message, highlight = f"建議使用 {environment['recommended_model']} 模型，請看亮起來的模型欄位。", "model"
        else:
            message, highlight = "執行緒建議留空，讓 Meeting Desk 自動選擇。", "threads"
        request = {"section": section, "highlight": highlight, "message": message}
        with self.reveal_lock:
            self.reveal_request = request
        focused = False
        if self.window_controls:
            try:
                self.window_controls["focus"]()
                focused = True
            except Exception:
                pass
            try:
                self.window_controls["reveal"](section)
            except Exception:
                pass
        elif hasattr(self, "last_ui_seen") and time.monotonic() - self.last_ui_seen > 5:
            self.last_ui_seen = time.monotonic()
            threading.Thread(target=webbrowser.open, args=(self.url,), daemon=True).start()
        return {"ok": True, "opened": True, "focused": focused, "section": section,
                "gpu": gpu_state, "recommended_model": environment["recommended_model"],
                "message": message, "next_step": "請使用者依畫面提示操作。"}

    def take_reveal(self) -> dict | None:
        with self.reveal_lock:
            request, self.reveal_request = self.reveal_request, None
        return request

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/?token={self.token}"

    def start_process(self, request: dict) -> str:
        # Validate the folder before starting the worker, including its root boundary.
        service = self.service_factory()
        folder = service.folder(request.get("folder", ""))
        with self.process_lock:
            if any(not item["done"] for item in self.processes.values()):
                raise ValueError("已有轉錄工作正在執行，請等待或取消。")
            job_id = secrets.token_urlsafe(18)
            state = {"done": False, "folder": str(folder), "events": [], "result": None,
                     "controller": CancellationController()}
            self.processes = {job_id: state}

        def worker():
            def progress(event):
                with self.process_lock:
                    state["events"].append(event)
            try:
                result = dispatch(service, request, state["controller"].token, progress)
                outcome = {"type": "result", "ok": True, **result}
            except Exception as exc:
                if is_frozen():
                    logging.getLogger("meeting_desk.launch").error("轉錄失敗：%s", exception_log_summary(exc))
                outcome = {"type": "result", "ok": False,
                           "cancelled": isinstance(exc, OperationCancelled),
                           "error": transcription_error_message(exc)}
            with self.process_lock:
                state["result"] = outcome
                state["done"] = True

        threading.Thread(target=worker, daemon=True).start()
        return job_id

    def select_audio(self) -> str:
        if not self.window_controls or "choose_audio" not in self.window_controls:
            raise ValueError("請用瀏覽器的檔案選擇器選擇音檔。")
        path = self.window_controls["choose_audio"]()
        if not path:
            return ""
        return dispatch(self.service_factory(), {"action": "inspect", "path": path})["path"]

    def upload_audio(self, stream, size: int, filename: str, modified_ms: int | None = None) -> str:
        if not 0 < size <= 8 * 1024 ** 3:
            raise ValueError("音檔大小須介於 1 byte 與 8 GB 之間。")
        name = Path(filename).name
        if name != filename or "\\" in name or Path(name).suffix.lower() not in AUDIO_EXTENSIONS:
            raise ValueError("請選擇支援的音訊或影片檔。")
        if shutil.disk_usage(tempfile.gettempdir()).free < size + 64 * 1024 * 1024:
            raise ValueError("暫存空間不足，請清出空間後重試。")
        path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="meeting-desk-audio-", suffix=Path(name).suffix,
                                             delete=False) as target:
                path = Path(target.name)
                remaining = size
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("音檔傳輸中斷，請重新選檔。")
                    target.write(chunk)
                    remaining -= len(chunk)
        except Exception as exc:
            if path is not None:
                path.unlink(missing_ok=True)
            if isinstance(exc, OSError):
                raise ValueError("暫存空間不足，請清出空間後重試。") from exc
            raise
        modified = modified_ms / 1000 if modified_ms and 0 < modified_ms <= (time.time() + 86400) * 1000 else None
        self.uploads[str(path)] = {"original_name": name, "modified": modified}
        return str(path)

    def one_click(self, path: str, title: str | None = None, meeting_time: str | None = None) -> dict:
        try:
            if self.has_active_process():
                raise ValueError("已有轉錄工作正在執行，請等待或取消。")
            service = self.service_factory()
            service.require_model()
            upload = self.uploads.get(path, {})
            info = service.inspect_audio(path, name_hint=upload.get("original_name"),
                                         mtime_hint=upload.get("modified"))
            imported = dispatch(service, {"action": "import", "path": path,
                                          "title": title or info["title"],
                                          "meeting_time": meeting_time or info["meeting_time"]})
        finally:
            if self.uploads.pop(path, None) is not None:
                Path(path).unlink(missing_ok=True)
        return {"meeting": imported["meeting"],
                "id": self.start_process({"action": "process", "folder": imported["meeting"]["id"]})}

    def has_active_process(self) -> bool:
        with self.process_lock:
            return any(not state["done"] for state in self.processes.values())

    def cancel_processes(self) -> None:
        with self.process_lock:
            controllers = [state["controller"] for state in self.processes.values() if not state["done"]]
        for controller in controllers:
            controller.cancel()


class RequestHandler(BaseHTTPRequestHandler):
    server: WebServer

    def log_message(self, format, *args):
        # Paths and query strings can contain the session token or local filenames.
        pass

    def _json(self, status: int, value: dict):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _trusted(self) -> bool:
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin is not None and origin != f"http://{host}"):
            self._json(403, {"ok": False, "error": "請從本機網頁介面開啟。"})
            return False
        return True

    def _authorized(self) -> bool:
        supplied = self.headers.get("X-Meeting-Desk-Token", "")
        if not hmac.compare_digest(supplied, self.server.token):
            self._json(401, {"ok": False, "error": "連線驗證失敗，請使用啟動時提供的網址。"})
            return False
        return True

    def _read_json(self):
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/json":
            raise ValueError("請提交 JSON 資料。")
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > MAX_BODY:
            raise ValueError("請求內容大小不合法。")
        value = json.loads(self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError("請求內容必須是物件。")
        return value

    def do_GET(self):
        if not self._trusted():
            return
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            if not self._authorized():
                return
            parts = path.split("/")
            if path == "/api/agent-connection":
                self._json(200, {"ok": True, **self.server.service_factory().agent_connection()})
            elif path == "/api/setup":
                service = self.server.service_factory()
                models = dependencies()["models"]
                folder = model_folder()
                existing_folder = folder
                while not existing_folder.exists():
                    existing_folder = existing_folder.parent
                free = shutil.disk_usage(existing_folder).free
                self._json(200, {"ok": True, "wizard": wizard_needed(service), "frozen": is_frozen(), "windows": is_windows(),
                                 "recommended_model": recommended_model(),
                                 "documents": str(documents_dir() / "MeetingRecords"),
                                 "model_folder": str(folder), "free": free,
                                 "gpu": {"detected": detect_nvidia(), "package_status": package_status(),
                                         "offer": detect_nvidia() and not service.settings.get("gpu_offer_answered", False)},
                                 "models": {name: {"size": spec["size"], "downloaded": verified_model(name),
                                            "present": model_path(name).is_file(),
                                            "enough_space": free >= (spec["size"] * 11 + 9) // 10}
                                            for name, spec in models.items()}})
            elif path == "/api/model/status":
                self._json(200, {"ok": True, **self.server.downloader.snapshot()})
            elif path == "/api/gpu/status":
                self._json(200, {"ok": True, "package_status": package_status(),
                                 "detected": detect_nvidia(), **self.server.cuda_downloader.snapshot()})
            elif path == "/api/ui/reveal":
                self.server.last_ui_seen = time.monotonic()
                self._json(200, {"ok": True, "request": self.server.take_reveal()})
            elif len(parts) == 4 and parts[2] == "process":
                with self.server.process_lock:
                    state = self.server.processes.get(parts[3])
                    if state:
                        value = {"ok": True, "done": state["done"],
                                 "events": list(state["events"]), "result": state["result"]}
                    else:
                        value = None
                self._json(200 if value else 404, value or {"ok": False, "error": "找不到工作。"})
            else:
                self._json(404, {"ok": False, "error": "找不到頁面。"})
            return
        item = FILES.get(path)
        if not item:
            self._json(404, {"ok": False, "error": "找不到頁面。"})
            return
        body = (STATIC / item[0]).read_bytes()
        if path == "/":
            self.server.last_ui_seen = time.monotonic()
        self.send_response(200)
        self.send_header("Content-Type", item[1])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self._trusted() or not self._authorized():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/audio/select":
                self._read_json()
                self._json(200, {"ok": True, "path": self.server.select_audio()})
            elif path == "/api/audio/upload":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise ValueError("音檔大小無效。") from exc
                filename = unquote(self.headers.get("X-Meeting-Desk-Filename", ""))
                try:
                    modified = int(self.headers.get("X-Meeting-Desk-Modified", "0"))
                except ValueError as exc:
                    raise ValueError("音檔時間無效。") from exc
                uploaded = self.server.upload_audio(self.rfile, size, filename, modified)
                self._json(200, {"ok": True, "path": uploaded})
            elif path == "/api/audio/start":
                request = self._read_json()
                self._json(202, {"ok": True, **self.server.one_click(request.get("path", ""),
                                                                      request.get("title"), request.get("meeting_time"))})
            elif path == "/api/audio/reveal":
                request = self._read_json()
                folder = self.server.service_factory().folder(request.get("folder", ""))
                paths = self.server.service_factory().paths(folder)
                target = paths["raw"] if paths["raw"].is_file() else folder
                show_in_folder(target)
                self._json(200, {"ok": True})
            elif path == "/api/job/reveal":
                request = self._read_json()
                job_id = request.get("job_id", "")
                if not isinstance(job_id, str) or not re.fullmatch(r"(?:clean|notes)-[0-9a-f]{32}", job_id):
                    raise ValueError("工作 ID 格式無效。")
                job_path = self.server.service_factory().root / ".llm_jobs" / "inbox" / f"{job_id}.json"
                if not job_path.is_file():
                    raise ValueError("找不到這份工作檔。")
                show_in_folder(job_path)
                self._json(200, {"ok": True})
            elif path == "/api/ui/reveal":
                request = self._read_json()
                self._json(200, self.server.queue_reveal(request.get("section", "gpu")))
            elif path in ("/api/window/close", "/api/window/cancel-close"):
                if self.server.window_controls is None:
                    self._json(404, {"ok": False, "error": "找不到頁面。"})
                    return
                self._read_json()
                if path == "/api/window/close":
                    self.server.window_controls["close"]()
                    self._json(200, {"ok": True})
                    self.wfile.flush()
                    threading.Thread(target=self.server.window_controls["destroy"], daemon=True).start()
                else:
                    self.server.window_controls["cancel_close"]()
                    self._json(200, {"ok": True})
            elif path == "/api/open-logs":
                self._read_json()
                folder = data_dir(Path(__file__).resolve().parents[2]) / "logs"
                folder.mkdir(parents=True, exist_ok=True)
                show_in_folder(folder)
                self._json(200, {"ok": True})
            elif path == "/api/action":
                # 提示詞管理沿用此受驗證的 action 入口，以本機路徑搬移，不接收上傳。
                request = self._read_json()
                if request.get("action") == "delete_meeting":
                    target = str(self.server.service_factory().folder(request.get("folder", "")))
                    with self.server.process_lock:
                        active = any(not item["done"] and item["folder"] == target
                                     for item in self.server.processes.values())
                    if active:
                        raise ValueError("這場會議仍在轉錄，請等完成或取消後再刪除。")
                if request.get("action") in {"process", "retranscribe"}:
                    raise ValueError("轉錄請使用可取消的工作介面。")
                if request.get("action") == "settings" and is_frozen():
                    values = request.get("settings", {})
                    with self.server.downloader.lock:
                        if values.get("model") not in dependencies()["models"] or not verified_model(values["model"]):
                            raise ValueError("請先下載並驗證選擇的模型。")
                        values["whisper_root"] = str(model_folder().parent)
                        result = dispatch(self.server.service_factory(), request)
                else:
                    result = dispatch(self.server.service_factory(), request)
                self._json(200, {"type": "result", "ok": True, **result})
            elif path == "/api/process":
                request = self._read_json()
                if request.get("action") not in {"process", "retranscribe"}:
                    raise ValueError("此介面只接受轉錄工作。")
                self._json(202, {"ok": True, "id": self.server.start_process(request)})
            elif path == "/api/model/start":
                request = self._read_json()
                if not is_frozen() and os.getenv("MEETING_DESK_FORCE_WIZARD") != "1":
                    raise ValueError("模型下載只供安裝版使用。")
                self.server.downloader.start(request.get("model", ""))
                self._json(202, {"ok": True})
            elif path == "/api/gpu/start":
                self._read_json()
                if not detect_nvidia():
                    raise ValueError("這台電腦沒有偵測到 NVIDIA 顯卡，請先確認驅動程式。")
                self.server.cuda_downloader.start()
                self._json(202, {"ok": True})
            elif path == "/api/gpu/cancel":
                self._read_json()
                self.server.cuda_downloader.cancel()
                self._json(200, {"ok": True})
            elif path == "/api/gpu/remove":
                self._read_json()
                self.server.cuda_downloader.remove(transcription_active=self.server.has_active_process())
                self._json(200, {"ok": True})
            elif path == "/api/model/cancel":
                self._read_json()
                self._json(200, {"ok": True, **self.server.downloader.cancel()})
            elif path == "/api/model/verify":
                request = self._read_json()
                if not is_frozen() and os.getenv("MEETING_DESK_FORCE_WIZARD") != "1":
                    raise ValueError("模型管理只供安裝版使用。")
                self.server.downloader.start_verify(request.get("model", ""))
                self._json(202, {"ok": True})
            elif path == "/api/model/delete":
                request = self._read_json()
                if not is_frozen() and os.getenv("MEETING_DESK_FORCE_WIZARD") != "1":
                    raise ValueError("模型管理只供安裝版使用。")
                name = request.get("model", "")
                if name not in dependencies()["models"]:
                    raise ValueError("請選擇 small 或 medium 模型。")
                with self.server.downloader.lock:
                    service = self.server.service_factory()
                    if service.settings["model"] == name:
                        raise ValueError("目前使用中的模型不能刪除。")
                    if self.server.downloader.thread and self.server.downloader.thread.is_alive():
                        raise ValueError("請先等模型工作結束。")
                    model_path(name).unlink(missing_ok=True)
                    verification_path(model_folder(), dependencies()["models"][name]["filename"]).unlink(missing_ok=True)
                self._json(200, {"ok": True})
            elif path == "/api/setup/complete":
                request = self._read_json()
                if not is_frozen() and os.getenv("MEETING_DESK_FORCE_WIZARD") != "1":
                    raise ValueError("首次設定只供安裝版使用。")
                name = request.get("model", "")
                if name not in dependencies()["models"] or not verified_model(name):
                    raise ValueError("模型尚未下載完成，或檔案驗證失敗。")
                if not isinstance(request.get("output_root"), str) or not request["output_root"].strip():
                    raise ValueError("請選擇會議資料夾。")
                output_root = Path(request["output_root"]).expanduser()
                if not output_root.is_absolute():
                    raise ValueError("會議資料夾請使用絕對路徑。")
                try:
                    output_root.mkdir(parents=True, exist_ok=True)
                    if not output_root.is_dir():
                        raise OSError("not a directory")
                except OSError as exc:
                    raise ValueError("無法建立會議資料夾，請檢查路徑與寫入權限。") from exc
                with self.server.downloader.lock:
                    if not verified_model(name):
                        raise ValueError("模型尚未下載完成，或檔案驗證失敗。")
                    service = self.server.service_factory()
                    result = service.save_settings({"output_root": str(output_root),
                                                    "whisper_root": str(model_folder().parent),
                                                    "model": name, "threads": 0,
                                                    "gpu_offer_answered": bool(request.get("gpu_offer_answered"))})
                self._json(200, {"ok": True, **result})
            elif path.startswith("/api/process/") and path.endswith("/cancel"):
                job_id = path.split("/")[3]
                with self.server.process_lock:
                    state = self.server.processes.get(job_id)
                    if state is None:
                        self._json(404, {"ok": False, "error": "找不到工作。"})
                        return
                    controller = state["controller"]
                controller.cancel()
                self._json(200, {"ok": True})
            else:
                self._json(404, {"ok": False, "error": "找不到頁面。"})
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"type": "result", "ok": False, **public_error(exc)})
        except Exception as exc:
            if is_frozen():
                logging.getLogger("meeting_desk.launch").error("請求失敗：%s", exception_log_summary(exc))
            self._json(500, {"type": "result", "ok": False,
                             "cancelled": isinstance(exc, OperationCancelled), **public_error(exc)})

"""MCP 轉錄工作。

轉錄交給獨立背景程序。MCP 用戶端斷線只結束這個 stdio 工作階段，
不會取消進行中的轉錄；新的工作階段用同一個 job_id 呼叫 transcribe_status。
只有 transcribe_cancel 會取消。
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from src.common.cancellation import CancellationController, OperationCancelled
from src.cuda_accelerator import selected_backend
from src.desktop.service import AUDIO_EXTENSIONS, LANGUAGES, REPO, DesktopService, atomic_json, dispatch, read_json
from src.platform_support import data_dir, default_transcription_backend_label, is_frozen, is_windows

_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_START_GRACE_SECONDS = 30.0
_KEEP_SECONDS = 7 * 24 * 60 * 60
_LOCAL_CONTROLLERS: dict[str, CancellationController] = {}
_LOCAL_GUARD = threading.Lock()


class AudioPathError(ValueError):
    """音檔路徑驗證失敗。"""


def _restore_pasted_path(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return re.sub(r"\\([\\ '\"()\[\]{}&;!#$?*])", r"\1", value)


def safe_error_summary(exc: Exception, limit: int = 300) -> str:
    """Expose a short diagnostic line without echoing commands or credentials."""
    diagnostic = getattr(exc, "diagnostic", None)
    candidates = (str(diagnostic or "").splitlines()[::-1] + str(exc).splitlines()[::-1])
    for line in candidates:
        line = "".join("" if unicodedata.category(ch).startswith("C") else ch for ch in line).strip()
        if not line or re.search(r"(?i)(token|secret|password|credential|api[_-]?key|bearer|--|\b[A-Z_][A-Z0-9_]*=|\s-[a-z]\b|[A-Z]:\\|[/\\](?:Users|home|private|tmp|opt|usr|Applications)[/\\])", line):
            continue
        return line[:limit]
    return "詳細原因未提供；請到工作台檢查本機轉錄紀錄。"


def local_audio_path(value: str) -> str:
    if not value or any(unicodedata.category(ch) == "Cc" for ch in value):
        raise AudioPathError("音檔路徑不可為空，也不可含控制字元。請選擇這台電腦上的音檔。")
    # 原字串若確實存在，保留檔名中真正的反斜線或引號。
    try:
        original_exists = Path(value).expanduser().exists()
    except (OSError, RuntimeError) as exc:
        raise AudioPathError("無法展開這個音檔路徑，請改用完整路徑。") from exc
    if not original_exists:
        value = _restore_pasted_path(value)
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        raise AudioPathError("請提供這台電腦的音檔路徑，不接受網址或 file://。")
    try:
        path = Path(value).expanduser()
    except (OSError, RuntimeError) as exc:
        raise AudioPathError("無法展開這個音檔路徑，請改用完整路徑。") from exc
    if not path.is_absolute():
        raise AudioPathError("請提供音檔的絕對路徑，或以 ~ 開頭的路徑。")
    try:
        resolved = path.resolve(strict=True)
        mode = resolved.stat().st_mode
    except (OSError, RuntimeError) as exc:
        raise AudioPathError("找不到音檔，請確認路徑與讀取權限。") from exc
    if not stat.S_ISREG(mode):
        raise AudioPathError("這個路徑不是一般音檔；請選擇檔案，不要選資料夾或裝置。")
    if resolved.suffix.lower() not in AUDIO_EXTENSIONS:
        raise AudioPathError("這個檔案的副檔名不是支援的音訊格式。")
    return str(resolved)


def default_jobs_dir() -> Path:
    return data_dir(REPO) / "mcp_transcription_jobs"


def worker_command(job_path: Path) -> list[str]:
    """與目前這支 Python（或打包後的執行檔）相同的背景轉錄命令。"""
    job = str(job_path)
    if is_frozen():
        return [str(Path(sys.executable).resolve()), "--mcp-transcribe-worker", job]
    return [sys.executable, "-m", "src.mcp_server.transcription_worker", job]


def _pid_alive(pid: object) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if is_windows():
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_path(path: Path) -> Path:
    return Path(str(path) + ".lock")


@contextmanager
def _job_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if is_windows():
            import msvcrt
            os.lseek(descriptor, 0, os.SEEK_SET)
            if path.stat().st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            deadline = time.monotonic() + 15
            while True:
                try:
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("轉錄工作檔暫時無法鎖定。")
                    time.sleep(0.02)
        else:
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if is_windows():
                import msvcrt
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _read_job(path: Path) -> dict:
    try:
        job = read_json(path)
    except json.JSONDecodeError:
        job = {}
    return job if isinstance(job, dict) else {}


def _update_job(path: Path, mutator) -> dict:
    with _job_lock(_lock_path(path)):
        job = _read_job(path)
        mutator(job)
        job["updated_at"] = time.time()
        atomic_json(path, job)
        return job


def _bind_controller(path: Path, controller: CancellationController) -> None:
    with _LOCAL_GUARD:
        _LOCAL_CONTROLLERS[str(Path(path).resolve())] = controller


def _unbind_controller(path: Path) -> None:
    with _LOCAL_GUARD:
        _LOCAL_CONTROLLERS.pop(str(Path(path).resolve()), None)


def _controller_for(path: Path) -> CancellationController | None:
    with _LOCAL_GUARD:
        return _LOCAL_CONTROLLERS.get(str(Path(path).resolve()))


def _initial_backend(settings: dict) -> str:
    if is_windows():
        accelerator = settings.get("accelerator", "auto") if isinstance(settings, dict) else "auto"
        return "GPU（NVIDIA CUDA）" if selected_backend(accelerator) == "gpu" else "CPU"
    return default_transcription_backend_label()


def _reap(proc: subprocess.Popen) -> None:
    try:
        proc.wait()
    except Exception:
        return


def spawn_detached(job_path: Path, command: list[str] | None = None) -> int:
    """啟動獨立背景程序。父行程結束（含 MCP stdio 斷線）不會取消它。"""
    command = list(command or worker_command(job_path))
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    if not is_frozen():
        repo = str(REPO)
        parts = [part for part in env.get("PYTHONPATH", "").split(os.pathsep) if part]
        if repo not in parts:
            env["PYTHONPATH"] = os.pathsep.join([repo, *parts]) if parts else repo
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "cwd": str(Path(sys.executable).resolve().parent if is_frozen() else REPO),
        "env": env,
    }
    if is_windows():
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        flags = detached | new_group | no_window
        try:
            proc = subprocess.Popen(command, creationflags=flags | breakaway, **kwargs)
        except OSError:
            proc = subprocess.Popen(command, creationflags=flags, **kwargs)
    else:
        proc = subprocess.Popen(command, start_new_session=True, **kwargs)
    threading.Thread(target=_reap, args=(proc,), daemon=True, name="meeting-desk-reap").start()
    return int(proc.pid)


def _reconcile(path: Path, job: dict) -> dict:
    if job.get("status") != "running":
        return job
    pid = job.get("pid")
    if _pid_alive(pid):
        return job
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        updated = float(job.get("updated_at") or 0)
        if updated and time.time() - updated < _START_GRACE_SECONDS:
            return job

    def fail(item: dict) -> None:
        if item.get("status") != "running":
            return
        item["status"] = "failed"
        item["stage"] = item.get("stage") or "failed"
        item["error"] = "轉錄程序已結束，但沒有完成。請再試一次。"
        item["error_summary"] = "背景轉錄已中斷。"

    return _update_job(path, fail)


def run_transcription_job(job_path: Path) -> None:
    """在背景程序（或測試用的同進程執行緒）裡跑完一筆轉錄。"""
    path = Path(job_path)
    controller = CancellationController()
    _bind_controller(path, controller)
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(0.1):
            try:
                if _read_job(path).get("cancel_requested"):
                    controller.cancel()
                    return
            except (OSError, json.JSONDecodeError, TimeoutError):
                continue

    watcher = threading.Thread(target=watch, daemon=True, name="meeting-desk-cancel-watch")
    watcher.start()
    try:
        try:
            if _read_job(path).get("cancel_requested"):
                controller.cancel()
            _update_job(path, lambda job: job.__setitem__("pid", os.getpid()))
            job = _read_job(path)
            service = DesktopService()
            if job.get("language"):
                service.settings["language"] = job["language"]

            def progress(event: dict) -> None:
                message = event.get("message")
                if isinstance(message, str) and len(message) > 300:
                    event = {**event, "message": message[:300]}

                def apply(item: dict) -> None:
                    item["stage"] = event.get("stage", item.get("stage"))
                    if event.get("status") == "backend" and event.get("message"):
                        item["backend"] = event["message"]
                    events = item.setdefault("progress_events", [])
                    events.append(event)
                    if len(events) > 200:
                        del events[:-200]

                _update_job(path, apply)

            try:
                result = dispatch(
                    service,
                    {"action": "process", "folder": job["meeting"]["id"]},
                    cancellation=controller.token,
                    progress=progress,
                )

                def finish(item: dict) -> None:
                    if item.get("status") != "running":
                        return
                    item["meeting"] = result.get("meeting", item.get("meeting"))
                    item["files"] = result.get("files") or {}
                    item["backend"] = result.get("backend", item.get("backend"))
                    item["language"] = result.get("language", item.get("language"))
                    item["status"] = "completed"
                    item["stage"] = "completed"
                    item["error"] = None

                _update_job(path, finish)
            except Exception as exc:
                cancelled = (
                    isinstance(exc, OperationCancelled)
                    or controller.is_cancelled()
                    or _read_job(path).get("cancel_requested")
                )

                def fail(item: dict) -> None:
                    if item.get("status") != "running":
                        return
                    item["status"] = "cancelled" if cancelled else "failed"
                    item["error"] = (
                        "轉錄已取消。" if item["status"] == "cancelled"
                        else "轉錄失敗。請檢查音檔、Whisper 與 FFmpeg 設定後重試。"
                    )
                    item["error_summary"] = None if item["status"] == "cancelled" else safe_error_summary(exc)

                _update_job(path, fail)
        except Exception as exc:
            def startup_failed(item: dict) -> None:
                if item.get("status") != "running":
                    return
                item["status"] = "failed"
                item["error"] = "轉錄失敗。請檢查音檔、Whisper 與 FFmpeg 設定後重試。"
                item["error_summary"] = safe_error_summary(exc)

            try:
                _update_job(path, startup_failed)
            except (OSError, TimeoutError):
                return
    finally:
        stop.set()
        _unbind_controller(path)


class TranscriptionManager:
    def __init__(self, *, jobs_dir: Path | None = None, spawn=None):
        self.jobs_dir = Path(jobs_dir) if jobs_dir is not None else default_jobs_dir()
        self._spawn = spawn or spawn_detached
        self._lock = threading.Lock()
        self._closed = False

    def _path(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("找不到這個轉錄工作，請確認 job_id。")
        root = self.jobs_dir.expanduser().resolve()
        path = (root / f"{job_id}.json").resolve()
        if path.parent != root:
            raise ValueError("找不到這個轉錄工作，請確認 job_id。")
        return path

    def _prune(self) -> None:
        root = self.jobs_dir.expanduser()
        if not root.is_dir():
            return
        cutoff = time.time() - _KEEP_SECONDS
        for path in root.glob("*.json"):
            try:
                job = _read_job(path)
            except OSError:
                continue
            updated = float(job.get("updated_at") or 0)
            if job.get("status") in {"completed", "failed", "cancelled"} and updated < cutoff:
                path.unlink(missing_ok=True)
                _lock_path(path).unlink(missing_ok=True)

    def _active_job(self) -> dict | None:
        root = self.jobs_dir.expanduser()
        if not root.is_dir():
            return None
        for path in sorted(root.glob("*.json")):
            try:
                job = _reconcile(path, _read_job(path))
            except (OSError, TimeoutError, ValueError):
                continue
            if job.get("status") == "running":
                return job
        return None

    def _load(self, job_id: str) -> dict:
        path = self._path(job_id)
        if not path.is_file():
            raise ValueError("找不到這個轉錄工作，請確認 job_id。")
        return _reconcile(path, _read_job(path))

    def start(self, path: str, title: str | None = None, meeting_time: str | None = None,
              language: str | None = None) -> dict:
        path = local_audio_path(path)
        if language is not None and language not in LANGUAGES:
            raise ValueError("轉錄語言不支援；請選 auto、zh、en、ja 或 ko。")
        if meeting_time is not None:
            try:
                datetime.strptime(meeting_time, "%Y-%m-%d %H:%M")
            except ValueError as exc:
                raise ValueError("會議時間請填成 YYYY-MM-DD HH:MM，例如 2026-12-01 10:00。") from exc
        with self._lock:
            if self._closed:
                raise ValueError("轉錄服務正在關閉，請重新連線後再試。")
        self._prune()
        active = self._active_job()
        if active is not None:
            raise ValueError(self._busy_message(active))
        service = DesktopService()
        if language is not None:
            service.settings["language"] = language
        effective_language = service.settings["language"]
        if not isinstance(effective_language, str) or effective_language not in LANGUAGES:
            effective_language = "auto"
        if isinstance(service.settings, dict):
            service.require_model()
        info = dispatch(service, {"action": "inspect", "path": path})
        imported = dispatch(service, {"action": "import", "path": path,
                                     "title": title if title is not None else info["title"],
                                     "meeting_time": meeting_time if meeting_time is not None else info["meeting_time"]})
        job_id = str(uuid.uuid4())
        settings = service.settings if isinstance(service.settings, dict) else {}
        record = {
            "job_id": job_id, "meeting": imported["meeting"], "status": "running",
            "language": effective_language, "stage": "queued", "progress_events": [],
            "error": None, "error_summary": None, "backend": _initial_backend(settings),
            "files": {}, "handoff": None, "handoff_error": None, "asked": False,
            "pid": None, "cancel_requested": False,
        }
        with self._lock:
            if self._closed:
                raise ValueError("轉錄服務正在關閉，請重新連線後再試。")
            active = self._active_job()
            if active is not None:
                raise ValueError(self._busy_message(active))
            job_path = self._path(job_id)
            record["updated_at"] = time.time()
            with _job_lock(_lock_path(job_path)):
                atomic_json(job_path, record)
        try:
            pid = self._spawn(job_path)
        except Exception as exc:
            _update_job(job_path, lambda job: job.update(
                status="failed", error="轉錄背景程序沒有啟動。", error_summary=safe_error_summary(exc)))
            raise ValueError("轉錄背景程序沒有啟動，請再試一次。") from exc
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            _update_job(job_path, lambda job: job.__setitem__("pid", pid))
        return {"job_id": job_id, "meeting": imported["meeting"], "status": "running",
                "next_step": "錄音已匯入並開始轉錄。請用 transcribe_status 定期查看進度，告訴使用者可能需要幾分鐘；可繼續等待，或用 transcribe_cancel 取消。連線中斷不會取消這次轉錄，下次連線用同一個 job_id 查詢即可。"}

    @staticmethod
    def _busy_message(active: dict) -> str:
        job_id = active.get("job_id") or ""
        return (f"已有一個錄音正在轉錄（job_id：{job_id}）。"
                "請用 transcribe_status 查看，或先用 transcribe_cancel 取消。")

    def _public(self, job: dict) -> dict:
        meeting = job.get("meeting")
        if job.get("status") == "completed" and isinstance(meeting, dict) and meeting.get("id"):
            try:
                current = DesktopService().meetings()["meetings"]
                meeting = next((row for row in current if row.get("id") == meeting["id"]), meeting)
            except (OSError, ValueError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                pass
        return {key: (meeting if key == "meeting" else job.get(key))
                for key in ("job_id", "meeting", "status", "stage", "error")} | {
            "progress_events": list(job.get("progress_events") or []),
            "handoff": job.get("handoff"),
            "backend": job.get("backend"),
            "language": job.get("language"),
            "files": dict(job.get("files") or {}),
            "error_summary": job.get("error_summary"),
            "handoff_error": job.get("handoff_error"),
        }

    def status(self, job_id: str, wait_seconds: int = 0) -> dict:
        if not isinstance(wait_seconds, int) or isinstance(wait_seconds, bool) or not 0 <= wait_seconds <= 25:
            raise ValueError("wait_seconds 請填 0 到 25 秒的整數。")
        deadline = time.monotonic() + wait_seconds
        previous = None
        while True:
            job = self._load(job_id)
            token = (job.get("status"), job.get("stage"), len(job.get("progress_events") or []))
            changed = previous is not None and token != previous
            if job.get("status") != "running" or wait_seconds <= 0 or changed or time.monotonic() >= deadline:
                return self._public(job)
            previous = token
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

    def claim_completion(self, job_id: str) -> bool:
        path = self._path(job_id)
        if not path.is_file():
            raise ValueError("找不到這個轉錄工作，請確認 job_id。")
        claimed = False

        def apply(job: dict) -> None:
            nonlocal claimed
            claimed = job.get("status") == "completed" and not job.get("asked")
            if claimed:
                job["asked"] = True

        _update_job(path, apply)
        return claimed

    def set_handoff(self, job_id: str, result: dict) -> None:
        path = self._path(job_id)
        _update_job(path, lambda job: job.__setitem__("handoff", result))

    def set_handoff_error(self, job_id: str, reason: str) -> None:
        path = self._path(job_id)
        _update_job(path, lambda job: job.__setitem__("handoff_error", reason))

    def cancel(self, job_id: str) -> dict:
        path = self._path(job_id)
        if not path.is_file():
            raise ValueError("找不到這個轉錄工作，請確認 job_id。")
        job = _reconcile(path, _read_job(path))
        if job.get("status") != "running":
            return {"job_id": job_id, "status": job.get("status"),
                    "next_step": "這個轉錄工作已結束，無須取消。可查看狀態，再決定是否清洗。"}
        _update_job(path, lambda item: item.__setitem__("cancel_requested", True))
        controller = _controller_for(path)
        if controller is not None:
            controller.cancel()
        return {"job_id": job_id, "status": "cancelling",
                "next_step": "已要求停止轉錄。請用 transcribe_status 確認是否停止；如果已完成，可選擇清洗或先檢查逐字稿。"}

    def close(self) -> None:
        """工作階段結束。不取消、也不終止已交給背景程序的轉錄。"""
        with self._lock:
            self._closed = True

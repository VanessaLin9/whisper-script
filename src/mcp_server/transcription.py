"""MCP 專用的轉錄工作管理；背景執行緒不接觸 MCP session。"""
from __future__ import annotations

import re
import stat
import threading
import time
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from src.common.cancellation import CancellationController, OperationCancelled
from src.desktop.service import AUDIO_EXTENSIONS, LANGUAGES, DesktopService, dispatch
from src.platform_support import is_windows
from src.cuda_accelerator import selected_backend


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


class TranscriptionManager:
    def __init__(self):
        self._lock = threading.Condition()
        self._jobs: dict[str, dict] = {}
        self._active: str | None = None
        self._closed = False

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
            if self._active is not None:
                raise ValueError("已有一個錄音正在轉錄，請等它完成或先取消。")
            job_id = str(uuid.uuid4())
            self._active = job_id
        try:
            service = DesktopService()
            if language is not None:
                service.settings["language"] = language
            effective_language = service.settings["language"]
            if isinstance(service.settings, dict):
                service.require_model()
            info = dispatch(service, {"action": "inspect", "path": path})
            imported = dispatch(service, {"action": "import", "path": path,
                                         "title": title if title is not None else info["title"],
                                         "meeting_time": meeting_time if meeting_time is not None else info["meeting_time"]})
            job = {"job_id": job_id, "meeting": imported["meeting"], "status": "running",
                   "language": effective_language,
                   "stage": "queued", "progress_events": [], "error": None,
                   "backend": ("GPU（NVIDIA CUDA）" if selected_backend(service.settings.get("accelerator", "auto")) == "gpu" else "CPU") if is_windows() else "Mac（Metal）",
                   "controller": CancellationController(), "asked": False, "handoff": None,
                   "handoff_error": None}
            with self._lock:
                if self._closed:
                    raise ValueError("轉錄服務正在關閉，請重新連線後再試。")
                self._jobs[job_id] = job
            worker = threading.Thread(target=self._run, args=(job_id, service), daemon=True,
                                      name="meeting-desk-transcription")
            job["thread"] = worker
            worker.start()
            return {"job_id": job_id, "meeting": imported["meeting"], "status": "running",
                    "next_step": "錄音已匯入並開始轉錄。請用 transcribe_status 定期查看進度，告訴使用者可能需要幾分鐘；可繼續等待，或用 transcribe_cancel 取消。"}
        except Exception:
            with self._lock:
                self._active = None
                self._lock.notify_all()
            raise

    def _run(self, job_id: str, service: DesktopService) -> None:
        job = self._jobs[job_id]
        def progress(event):
            with self._lock:
                job["stage"] = event.get("stage", job["stage"])
                if event.get("status") == "backend":
                    job["backend"] = event.get("message", "CPU")
                job["progress_events"].append(event)
                self._lock.notify_all()
        try:
            result = dispatch(service, {"action": "process", "folder": job["meeting"]["id"]},
                              cancellation=job["controller"].token, progress=progress)
            with self._lock:
                job["meeting"] = result["meeting"]
                job["files"] = result.get("files", {})
                job["backend"] = result.get("backend", "CPU")
                job["language"] = result.get("language", job["language"])
                job["status"] = "completed"
                job["stage"] = "completed"
        except Exception as exc:
            with self._lock:
                job["status"] = "cancelled" if isinstance(exc, OperationCancelled) or job["controller"].is_cancelled() else "failed"
                job["error"] = "轉錄已取消。" if job["status"] == "cancelled" else "轉錄失敗。請檢查音檔、Whisper 與 FFmpeg 設定後重試。"
                job["error_summary"] = safe_error_summary(exc) if job["status"] == "failed" else None
        finally:
            with self._lock:
                if self._active == job_id:
                    self._active = None
                self._lock.notify_all()

    def status(self, job_id: str, wait_seconds: int = 0) -> dict:
        if not isinstance(wait_seconds, int) or isinstance(wait_seconds, bool) or not 0 <= wait_seconds <= 25:
            raise ValueError("wait_seconds 請填 0 到 25 秒的整數。")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ValueError("找不到這個轉錄工作，請確認 job_id。")
            if job["status"] == "running" and wait_seconds:
                count = len(job["progress_events"])
                self._lock.wait_for(lambda: job["status"] != "running" or len(job["progress_events"]) > count, wait_seconds)
            return {key: job[key] for key in ("job_id", "meeting", "status", "stage", "error")} | {
                "progress_events": list(job["progress_events"]), "handoff": job["handoff"],
                "backend": job["backend"], "language": job["language"], "files": job.get("files", {}),
                "error_summary": job.get("error_summary"), "handoff_error": job.get("handoff_error")}

    def claim_completion(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs[job_id]
            if job["status"] != "completed" or job["asked"]:
                return False
            job["asked"] = True
            return True

    def set_handoff(self, job_id: str, result: dict) -> None:
        with self._lock:
            self._jobs[job_id]["handoff"] = result

    def set_handoff_error(self, job_id: str, reason: str) -> None:
        with self._lock:
            self._jobs[job_id]["handoff_error"] = reason

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ValueError("找不到這個轉錄工作，請確認 job_id。")
            running = job["status"] == "running"
            controller = job["controller"]
        requested = running and controller.cancel()
        return {"job_id": job_id, "status": "cancelling" if requested else job["status"],
                "next_step": "已要求停止轉錄。請用 transcribe_status 確認是否停止；如果已完成，可選擇清洗或先檢查逐字稿。" if requested
                else "這個轉錄工作已結束，無須取消。可查看狀態，再決定是否清洗。"}

    def close(self) -> None:
        deadline = time.monotonic() + 5.0
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
        for job in jobs:
            if job["status"] == "running":
                job["controller"].cancel()
        for job in jobs:
            worker = job.get("thread")
            if worker:
                worker.join(max(0.0, deadline - time.monotonic()))

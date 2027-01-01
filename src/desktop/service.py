"""File-backed desktop workflow shared by the native UI and offline tests.

Desktop state is additive. A user-confirmed retranscription archives old artifacts
before generating new ones. Each mutation holds a per-workspace lock.
"""
from __future__ import annotations

import hashlib
import errno
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from env_loader import load_env
from env_loader import validate_model_language
from src import prompt_transfer
from src import notes_formats
from src.common.cancellation import OperationCancelled
from src.desktop.editing import edit_token, effective_paths, file_hash, parse_srt, revise_srt, store_revision
from src.desktop.jobs import (
    JobRejected,
    build_clean_job,
    build_notes_job,
    contract_digest,
    ensure_job_shape,
    file_sha256,
    merged_segment_text,
    new_clean_job_id,
    new_notes_job_id,
    segment_mismatch,
    stale_reasons,
    validated_notes_outputs,
    validated_outbox_file,
)
from src.desktop.segments import SegmentationError, write_job_segments
from src.common.error_log import exception_log_summary
from src.output_manager import SourceDescriptor, SourceKind, create_workspace, plan_workspace
from src.output_manager.types import WorkspaceError, WorkspaceStage
from src.platform_support import default_meeting_root, default_transcription_backend_label, default_whisper_threads, file_lock, find_executable, config_dir, data_dir, is_frozen, is_macos, is_windows, subprocess_window_flags, open_directory, local_timezone
from src.output_manager.workspace import exclusive_write_text
from src.postprocessing.preparer import prepare_file
from src.prompt_profiles import BUILTIN_PROFILE_KEY, default_prompt_notes_dir, load_prompt_profiles
from src.transcription.core import transcribe
from src.transcription.types import ArtifactKind, TranscribeRequest, TranscriptionError
from src.cuda_accelerator import detect_nvidia, package_folder, package_status, recommended_model, selected_backend, transcriptions_active
from src.agent_connection import connection_info, recent_seen

REPO = Path(__file__).resolve().parents[2]
def local_timestamp() -> str:
    return datetime.now().astimezone().isoformat()


def recording_timezone():
    """Interpret recording and meeting times in the machine's local timezone."""
    return local_timezone()
AUDIO_EXTENSIONS = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".aiff", ".aif", ".mp4", ".caf", ".ogg"}
STATE_NAME = "desktop_state.json"
logger = logging.getLogger(__name__)
_WORK_NAME = re.compile(r"\.whisper-work-[0-9a-f]{32}")
_STALE_SECONDS = 24 * 60 * 60
_GENERIC_TRANSCRIPTION_ERROR = "處理未完成。請檢查音檔、模型與磁碟空間後重試。"
LANGUAGES = {"auto", "zh", "en", "ja", "ko"}
SETTINGS_VERSION = 2
LEGACY_MISSING_NOTES_PROFILE = "找不到建立會議記錄工作所需的提示詞 profile"
OPTIONAL_NOTES_NEXT_STEP = "清洗稿已確認。會議記錄為選用；選擇格式（預設已選好），再按「準備會議記錄交接」。"
NOTES_JOB_NEXT_STEP = ("清洗稿已確認，會議記錄工作已建立。請把交接指令交給 AI 助理產出結果；"
                       "要再看或複製指令，可按「準備會議記錄交接」。完成後按「匯入會議記錄」。")


def agent_instruction(title: str, job_id: str, job_path: str, summary: bool = False) -> str:
    kind = "會議記錄" if summary else "清洗"
    return (f"請用 Meeting Desk MCP 處理這場會議的{kind}工作。\n"
            f"會議名稱：{title}\n工作 ID：{job_id}\n"
            f"如果沒有安裝 Meeting Desk MCP，請直接讀取這份工作 JSON，依照其中的契約處理並將結果寫入 outbox：{job_path}\n"
            "完成後請告訴我回到 Meeting Desk 匯入結果。")


def transcription_language(folder: Path, stem: str, configured: str) -> str:
    """Use whisper.cpp's JSON language when present, otherwise the requested language."""
    path = folder / f"{stem}_transcription.json"
    try:
        document = read_json(path)
        result = document.get("result", {}) if isinstance(document, dict) else {}
        detected = result.get("language") if isinstance(result, dict) else None
        if isinstance(detected, str) and re.fullmatch(r"[a-z]{2,3}", detected):
            return detected
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        pass
    return configured


def transcription_error_message(exc: Exception) -> str:
    if isinstance(exc, OperationCancelled):
        return "轉錄已取消。"
    message = exc.message if isinstance(exc, TranscriptionError) else str(exc)
    if (isinstance(exc, (TranscriptionError, ValueError))
            and re.search(r"[\u3400-\u9fff]", message)
            and not re.search(r"WinError|Access is denied", message, re.IGNORECASE)
            and not (isinstance(exc, TranscriptionError) and exc.cause
                     and str(exc.cause) and str(exc.cause) in message)):
        return message
    return _GENERIC_TRANSCRIPTION_ERROR


class DuplicateImportError(ValueError):
    def __init__(self, meeting: dict):
        self.meeting = {"id": meeting["id"], "title": meeting["title"]}
        super().__init__(f"這個錄音已經匯入過了（會議：{meeting['title']}），不會覆蓋原本的檔案。")


def _transcription_progress_payload(event) -> dict:
    """把核心進度事件轉成桌面 JSON（PR #58）。

    有值才帶 percent／remaining_minutes；percent 為 0 仍要帶出，缺值時省略欄位。
    """
    payload = {"stage": event.stage.value, "status": event.status.value, "message": event.detail}
    if event.percent is not None:
        payload["percent"] = event.percent
    if event.remaining_minutes is not None and event.remaining_minutes >= 1:
        payload["remaining_minutes"] = event.remaining_minutes
    return payload


def public_error(exc: Exception) -> dict:
    result = {"error": str(exc)}
    if isinstance(exc, DuplicateImportError):
        result["existing_meeting"] = exc.meeting
    return result


def _cleanup_warning(message: str, exc: OSError) -> None:
    summary = exception_log_summary(exc)
    logger.warning("%s（%s）", message, summary)
    if is_frozen():
        logging.getLogger("meeting_desk.launch").warning("%s（%s）", message, summary)


_AUDIO_DIGEST_CACHE: dict[tuple[str, int, int], str] = {}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def cached_digest(path: Path) -> str:
    """Hash a file in 1 MB chunks, reusing the result while size and mtime stay the same."""
    resolved = path.resolve()
    stat = resolved.stat()
    key = (str(resolved), stat.st_size, stat.st_mtime_ns)
    cached = _AUDIO_DIGEST_CACHE.get(key)
    if cached:
        return cached
    value = digest(resolved)
    _AUDIO_DIGEST_CACHE[key] = value
    return value


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".desktop-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def meeting_lock(folder: Path):
    key = hashlib.sha256(os.fsencode(folder.resolve())).hexdigest()
    with file_lock(data_dir(REPO) / "locks" / f"{key}.lock"):
        yield


def cleanup_stale_work(root: Path) -> None:
    cutoff = time.time() - _STALE_SECONDS
    local = data_dir(REPO) / "transcription"
    locations = [local]
    if root.is_dir():
        locations.extend(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())
    for location in locations:
        if not location.is_dir():
            continue
        for path in location.iterdir():
            if not (_WORK_NAME.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
                    or path.name == ".desktop.lock" and path.is_file() and not path.is_symlink()):
                continue
            try:
                if location == local and path.stat().st_mtime > cutoff:
                    continue
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            except OSError as exc:
                _cleanup_warning("舊暫存清理失敗", exc)


class DesktopService:
    def __init__(self, repo: Path = REPO, settings: dict | None = None):
        self.repo = repo
        env = {} if is_frozen() else (load_env(repo / ".env") if (repo / ".env").exists() else {})
        self.settings_path = config_dir(repo) / "desktop_settings.json"
        whisper_root = Path(env.get("WHISPER_ROOT", str(Path.home() / "whisper.cpp")))
        self.settings = {
            "output_root": env.get("MEETING_RECORDS_DIR", str(default_meeting_root())),
            "whisper_root": str(whisper_root), "model": recommended_model(windows=is_windows(), detected=detect_nvidia()), "language": "auto",
            "threads": int(env.get("THREADS", 0)), "accelerator": "auto", "gpu_offer_answered": False,
        }
        saved = read_json(self.settings_path)
        if saved.get("language") == "zh" and saved.get("settings_version", 0) < SETTINGS_VERSION:
            saved["language"] = "auto"
        self.settings.update(saved)
        if settings:
            self.settings.update(settings)
        if self.settings.get("threads") == os.cpu_count():
            self.settings["threads"] = 0
        try:
            cleanup_stale_work(self.root)
        except OSError as exc:
            _cleanup_warning("舊暫存檢查失敗", exc)

    @property
    def root(self) -> Path:
        return Path(self.settings["output_root"]).expanduser().resolve()

    def require_model(self) -> None:
        model = self.settings["model"]
        validate_model_language(model, self.settings["language"])
        root = Path(self.settings["whisper_root"]).expanduser()
        if not (root / f"models/ggml-{model}.bin").is_file():
            raise ValueError(f"{model} 模型尚未下載。請在 Meeting Desk 完成模型下載，再重新開始轉錄。")

    def agent_connection(self) -> dict:
        return {**connection_info(self.repo), "first_run": not self.settings_path.is_file()}

    def environment(self) -> dict:
        root = Path(self.settings["whisper_root"]).expanduser()
        whisper_cli = self._executable("whisper-cli", root=root)
        checks = [
            {"name": "Whisper 執行檔", "ok": whisper_cli is not None and (os.name == "nt" or os.access(whisper_cli, os.X_OK))},
            {"name": f"{self.settings['model']} 多語言模型", "ok": (root / f"models/ggml-{self.settings['model']}.bin").is_file()},
            {"name": "FFmpeg", "ok": self._executable("ffmpeg") is not None},
        ]
        profiles = [{"key": key, "label": value["label"], "available": bool(value.get("local_path"))}
                    for key, value in load_prompt_profiles().items() if key != "new"]
        detected = detect_nvidia()
        status = package_status()
        model = recommended_model(windows=is_windows(), detected=detected)
        if is_windows():
            if not detected:
                advice = "沒有偵測到 NVIDIA 顯卡。建議使用 small 模型；不用開啟設定頁，可以直接開始轉錄。medium 在 CPU 上會明顯變慢。"
            elif status == "損毀":
                advice = "偵測到 NVIDIA，但 GPU 加速套件損毀。請先呼叫 open_settings（section=gpu），再請使用者按亮起來的「移除套件」；之後可自行重新下載，並使用 medium 模型。"
            elif status != "已安裝":
                advice = "偵測到 NVIDIA，但尚未下載 GPU 加速套件。請先呼叫 open_settings（section=gpu），再請使用者按亮起來的「下載套件」，並使用 medium 模型。"
            elif self.settings.get("accelerator") == "cpu":
                advice = "偵測到 NVIDIA 且套件已安裝，目前強制使用 CPU。不用開啟設定頁，可以直接開始轉錄；建議使用 medium 模型。"
            else:
                advice = "偵測到 NVIDIA 且套件已安裝。不用開啟設定頁，可以直接開始轉錄；建議使用 medium 模型。"
        elif is_macos():
            advice = "Mac 會自動使用 Metal。建議使用 medium 模型，不需要 CUDA 套件；不用開啟設定頁，可以直接開始轉錄。"
        else:
            advice = "這台 Linux 電腦會使用 CPU 轉錄。建議使用 medium 模型，不需要 CUDA 套件；不用開啟設定頁，可以直接開始轉錄。"
        return {"settings": self.settings, "language": self.settings["language"], "checks": checks, "profiles": profiles,
                "gpu": {"detected": detected, "package_status": status,
                        "backend": selected_backend(self.settings.get("accelerator", "auto"), detected=detected),
                        "offer": detected and not self.settings.get("gpu_offer_answered", False)},
                "auto_threads": default_whisper_threads(), "recommended_model": model, "advice": advice}

    def prompts_info(self) -> dict:
        return prompt_transfer.prompts_info(default_prompt_notes_dir())

    def list_notes_formats(self) -> dict:
        return {"formats": notes_formats.list_formats()}

    def suggest_notes_format(self, selected: str = "auto", mode: str = "create", edit_key: str = "") -> dict:
        return notes_formats.suggest_format(selected, mode=mode, edit_key=edit_key)

    def normalize_notes_format_key(self, value: str, original_key: str = "") -> dict:
        return {"key": notes_formats.available_key(value, exclude=original_key or None)}

    def save_notes_format(self, key: str = "", label: str = "", description: str = "",
                          mode: str | None = None, original_key: str | None = None) -> dict:
        return {"format": notes_formats.save_format(key, label, description, mode=mode, original_key=original_key)}

    def delete_notes_format(self, key: str) -> dict:
        return notes_formats.delete_format(key)

    def select_notes_options(self, value: str, notes_format: str, profile: str = "") -> dict:
        folder = self.folder(value)
        selected = notes_formats.resolve_format(notes_format)
        if profile and (profile == BUILTIN_PROFILE_KEY or profile == "new" or
                        profile not in load_prompt_profiles()):
            raise ValueError("找不到背景提示詞，請重新選擇。")
        with meeting_lock(folder):
            state = read_json(folder / STATE_NAME)
            state.update(notes_format=selected["key"], notes_profile=profile or "")
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder)}

    def export_prompts(self, destination: str, *, dry_run=True, on_warning="all", preview_token=None) -> dict:
        return prompt_transfer.export_prompts(default_prompt_notes_dir(), destination, dry_run=dry_run,
                                              on_warning=on_warning, preview_token=preview_token)

    def import_prompts(self, source: str, *, dry_run=True, on_conflict="skip", preview_token=None) -> dict:
        return prompt_transfer.import_prompts(default_prompt_notes_dir(), source, dry_run=dry_run,
                                              on_conflict=on_conflict, preview_token=preview_token)

    def create_prompt_template(self) -> dict:
        return prompt_transfer.create_prompt_template(default_prompt_notes_dir())

    def open_prompts_dir(self) -> dict:
        directory = default_prompt_notes_dir()
        try:
            if directory.exists() and not directory.is_dir():
                raise ValueError("提示詞目錄不是資料夾，請檢查設定後重試。")
            directory.mkdir(parents=True, exist_ok=True)
            open_directory(directory)
        except OSError as exc:
            raise ValueError("無法讀寫提示詞檔案，請確認路徑、權限及磁碟空間後重試。") from exc
        return self.prompts_info()

    def _executable(self, name: str, *, root: Path | None = None) -> Path | None:
        try:
            return find_executable(name, settings=self.settings, whisper_root=root or self.settings["whisper_root"])
        except FileNotFoundError:
            return None

    def save_settings(self, values: dict) -> dict:
        if values.get("model") not in {"tiny", "base", "small", "medium", "large-v3"}:
            raise ValueError("請選擇多語言模型。")
        language = values.get("language", self.settings.get("language", "auto"))
        if language not in LANGUAGES:
            raise ValueError("轉錄語言請選擇自動偵測、中文、英文、日文或韓文。")
        validate_model_language(values["model"], language)
        threads = int(values.get("threads") or 0)
        if not 0 <= threads <= 256:
            raise ValueError("執行緒請留空使用自動，或輸入 1 到 256。")
        accelerator = values.get("accelerator", self.settings.get("accelerator", "auto"))
        if accelerator not in {"auto", "cpu"}:
            raise ValueError("加速方式請選擇自動或 CPU。")
        for key in ("output_root", "whisper_root"):
            if not values.get(key, "").strip():
                raise ValueError("資料夾路徑不可空白。")
            self.settings[key] = str(Path(values[key]).expanduser().resolve())
        self.settings.update(model=values["model"], threads=threads, language=language,
                             settings_version=SETTINGS_VERSION, accelerator=accelerator)
        if "gpu_offer_answered" in values:
            self.settings["gpu_offer_answered"] = bool(values["gpu_offer_answered"])
        atomic_json(self.settings_path, self.settings)
        return self.environment()

    def settings_root_changed(self, value: str) -> dict:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("請填寫會議資料夾位置。")
        return {"changed": Path(value).expanduser().resolve() != self.root}

    def folder(self, value: str) -> Path:
        candidate = Path(value).expanduser()
        if candidate.is_symlink():
            raise ValueError("會議資料夾不可是捷徑，請選擇真正的會議資料夾。")
        path = candidate.resolve()
        if path.parent != self.root or not path.is_dir():
            raise ValueError("請選擇目前會議資料夾內的會議。")
        return path

    def delete_meeting(self, value: str) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            # Recheck after acquiring the lock; rmtree unlinks nested symlinks without following them.
            if folder.is_symlink() or folder.parent != self.root or not folder.is_dir():
                raise ValueError("會議資料夾位置已改變，請重新整理清單。")
            if not ((folder / "source_meta.json").is_file() or list(folder.glob("*_transcription.txt"))):
                raise ValueError("這不是會議資料夾，不會刪除。")
            shutil.rmtree(folder)
        return {"deleted": str(folder)}

    def retranscribe_warning(self, value: str) -> dict:
        folder = self.folder(value)
        state = read_json(folder / STATE_NAME)
        paths = self.paths(folder)
        if not paths["raw"].is_file():
            raise ValueError("這場會議還沒有逐字稿，請直接開始轉錄。")
        edited = bool(state.get("edits")) or (folder / "manual_revisions").exists()
        cleaned = paths["cleaned"].exists() or bool(state.get("quality"))
        return {"edited": edited, "cleaned": cleaned,
                "message": "會重新產生逐字稿、時間軸及預清洗稿。"
                + ("這場會議已有人工訂正或清洗稿，舊稿和筆記會先備份在會議資料夾的「轉錄前備份」內。" if edited or cleaned else
                   "舊的轉錄檔會先備份在會議資料夾的「轉錄前備份」內。")
                + " 新逐字稿需要重新清洗及確認。"}

    def _backup_transcription(self, folder: Path, state: dict) -> Path:
        paths = self.paths(folder)
        stem = paths["raw"].name.removesuffix("_transcription.txt")
        names = [f"{stem}_transcription{suffix}" for suffix in
                 (".txt", ".srt", ".json", "_prepared.txt", "_prepared.txt.manifest.json", "_cleaned.txt")]
        names += [f"{stem}_norm16k.wav", "manual_revisions", "meeting_notes", STATE_NAME]
        existing = [folder / name for name in names if (folder / name).exists() or (folder / name).is_symlink()]
        if any(path.is_symlink() for path in existing):
            raise ValueError("會議產出含捷徑，請先自行檢查；不會覆蓋檔案。")
        backup = folder / "轉錄前備份" / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        backup.mkdir(parents=True)
        try:
            for path in existing:
                if path.is_dir():
                    shutil.copytree(path, backup / path.name, symlinks=True)
                else:
                    shutil.copy2(path, backup / path.name)
        except Exception:
            shutil.rmtree(backup)
            raise
        self._retire_previous_clean_job(state)
        self._retire_previous_notes_job(state)
        for path in existing:
            if path.name == STATE_NAME:
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        for key in ("edits", "edit_history", "quality", "handoff", "handoffs", "raw_hash", "prepared_hash", "warnings", "profile", "prompt_hash"):
            state.pop(key, None)
        return backup

    def paths(self, folder: Path) -> dict[str, Path]:
        meta = read_json(folder / "source_meta.json")
        if not isinstance(meta, dict):
            raise ValueError("這場會議的來源設定格式有誤，請檢查資料夾。")
        raw = sorted(folder.glob("*_transcription.txt"))
        state = read_json(folder / STATE_NAME)
        if not isinstance(state, dict):
            raise ValueError("這場會議的處理狀態格式有誤，請檢查資料夾。")
        chosen = state.get("selected_raw")
        if chosen is not None:
            if not isinstance(chosen, str) or chosen not in {path.name for path in raw}:
                raise ValueError("先前選擇的原始逐字稿已不存在，請重新選擇。")
            stem = chosen.removesuffix("_transcription.txt")
        elif len(raw) > 1:
            raise ValueError(f"這個資料夾裡有 {len(raw)} 份錄音的逐字稿，Meeting Desk 一次只能處理一份。請選擇要處理哪一份，或把另一份移到新的會議資料夾。")
        else:
            stem = raw[0].name.removesuffix("_transcription.txt") if raw else meta.get("safe_stem")
        if not stem or Path(stem).name != stem or stem in {".", ".."}:
            raise ValueError("找不到會議來源或原始逐字稿。")
        return {"raw": folder / f"{stem}_transcription.txt",
                "srt": folder / f"{stem}_transcription.srt",
                "prepared": folder / f"{stem}_transcription_prepared.txt",
                "cleaned": folder / f"{stem}_transcription_cleaned.txt"}

    def row(self, folder: Path) -> dict:
        candidates = [path.name for path in sorted(folder.glob("*_transcription.txt"))]
        state = {}
        try:
            state = read_json(folder / STATE_NAME)
            if not isinstance(state, dict):
                state = {}
                raise ValueError("這場會議的處理狀態格式有誤，請檢查資料夾。")
            paths = self.effective(folder, state)
        except (ValueError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            try:
                display_date = datetime.strptime(folder.name[:15], "%Y-%m-%d_%H%M").strftime("%Y-%m-%d %H:%M")
                fallback_title = folder.name[16:]
            except ValueError:
                display_date, fallback_title = "時間未確認", folder.name
            message = (str(exc) if type(exc) is ValueError else
                       "無法讀取這場會議的來源設定，請檢查資料夾。")
            return {"id": str(folder), "title": state.get("title", fallback_title), "date": display_date,
                    "status": "需要整理", "needs_organization": True, "organization_message": message,
                    "raw_candidates": candidates, "error": "", "warnings": [], "next_step": message,
                    "profile": "", "notes_profile": "", "notes_format": "auto", "raw": False, "prepared": False, "corrected": False,
                    "cleaned": False, "reviewed": False, "notes": False, "clean_handoff": False, "files": {}}
        status = "待轉錄"
        if paths["raw"].exists():
            status = "待預清洗"
        if paths["prepared"].exists():
            status = "待 LLM 清洗"
        if paths["corrected"].exists():
            status = "已人工訂正 · 待 LLM 清洗"
        if paths["cleaned"].exists():
            status = "待檢查清洗稿"
        quality = state.get("quality", {})
        if (quality.get("status") == "passed" and paths["cleaned"].exists()
                and paths["input"].exists() and paths["raw"].exists()
                and self.quality_matches(quality, paths)):
            status = "已有會議記錄" if self._imported_notes_path(folder, state) else "清洗已確認"
        if quality.get("status") in {"stale", "failed"} and paths["cleaned"].exists():
            status = "內容已變更 · 待重新檢查"
        if state.get("status") in {"failed", "cancelled", "running"}:
            # A running snapshot is never proof a worker survived app/process exit.
            status = {"failed": "處理失敗 · 可重試", "cancelled": "已取消 · 可繼續", "running": "處理中／可續跑"}[state["status"]]
        elif state.get("warnings"):
            status += " · 轉錄警告"
        try:
            display_date = datetime.strptime(folder.name[:15], "%Y-%m-%d_%H%M").strftime("%Y-%m-%d %H:%M")
            fallback_title = folder.name[16:]
        except ValueError:
            display_date, fallback_title = "時間未確認", folder.name
        error = state.get("error", "")
        optional_notes = status == "清洗已確認" and state.get("profile") in {None, "", BUILTIN_PROFILE_KEY}
        if (optional_notes and state.get("status") == "reviewed" and isinstance(error, str)
                and error.startswith("內容已確認，但自動建立會議記錄工作失敗：")
                and LEGACY_MISSING_NOTES_PROFILE in error):
            error = ""
        notes_record = self._stage_record(state, "notes") if status == "清洗已確認" else None
        if status == "已有會議記錄":
            next_step = "會議記錄已匯入，可在下方預覽；需要新版時可重新準備交接。"
        elif notes_record and notes_record.get("status") in {"queued", "running", "done"}:
            next_step = NOTES_JOB_NEXT_STEP
        elif optional_notes:
            next_step = OPTIONAL_NOTES_NEXT_STEP
        elif status == "清洗已確認" and error:
            next_step = "清洗稿已確認。請檢查會議記錄工作建立失敗的原因後重試。"
        else:
            next_step = ("先到「接上 AI 助理」設定，才能請助理清洗。"
                         if paths["prepared"].exists() and not paths["cleaned"].exists() and not recent_seen(self.repo) else "")
        return {"id": str(folder), "title": state.get("title", fallback_title),
                "date": display_date, "status": status, "needs_organization": False,
                "organization_message": "", "raw_candidates": [],
                "error": error, "warnings": state.get("warnings", []),
                "next_step": next_step,
                "profile": state.get("profile", ""),
                "notes_profile": (state.get("notes_profile", state.get("profile"))
                                  if state.get("notes_profile", state.get("profile")) not in {None, BUILTIN_PROFILE_KEY} else ""),
                "notes_format": state.get("notes_format") or "auto",
                "raw": paths["raw"].exists(), "prepared": paths["prepared"].exists(),
                "corrected": paths["corrected"].exists(),
                "cleaned": paths["cleaned"].exists(), "reviewed": status in {"清洗已確認", "已有會議記錄"},
                "notes": self._imported_notes_path(folder, state) is not None,
                "clean_handoff": state.get("handoffs", {}).get("clean", {}).get("status") in {"queued", "running", "done"},
                "files": {key: str(paths[key]) for key in ("raw", "srt") if paths[key].is_file()}}

    def effective(self, folder: Path, state: dict | None = None) -> dict[str, Path]:
        return effective_paths(folder, self.paths(folder), state if state is not None else read_json(folder / STATE_NAME))

    def select_raw(self, value: str, filename: str) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            candidates = {path.name for path in folder.glob("*_transcription.txt") if path.is_file()}
            if not isinstance(filename, str) or filename not in candidates:
                raise ValueError("這份原始逐字稿已不存在，請重新整理會議清單。")
            state = read_json(folder / STATE_NAME)
            if not isinstance(state, dict):
                raise ValueError("這場會議的處理狀態格式有誤，請檢查資料夾。")
            state["selected_raw"] = filename
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder)}

    @staticmethod
    def quality_matches(quality: dict, paths: dict[str, Path]) -> bool:
        return (quality.get("input_hash") == file_hash(paths["input"])
                and quality.get("raw_hash") == file_hash(paths["raw"])
                and quality.get("cleaned_hash") == file_hash(paths["cleaned"])
                and ("timeline_hash" not in quality or quality["timeline_hash"] == file_hash(paths["srt"])))

    def quality_result(self, paths: dict[str, Path], state: dict) -> dict:
        original = paths["input"].read_text(encoding="utf-8")
        text = paths["cleaned"].read_text(encoding="utf-8")
        reduction = 1 - len(text.strip()) / max(1, len(original.strip()))
        return {"status": "failed" if reduction > .20 else "pending_review",
                "input_hash": digest(paths["input"]), "semantic_input": str(paths["input"]),
                "raw_hash": digest(paths["raw"]), "cleaned_hash": digest(paths["cleaned"]),
                "timeline_hash": file_hash(paths["srt"]),
                "input_chars": len(original.strip()), "cleaned_chars": len(text.strip()),
                "semantic_input_bytes": paths["input"].stat().st_size, "cleaned_bytes": paths["cleaned"].stat().st_size,
                "reduction_ratio": reduction, "checked_at": local_timestamp(),
                "profile": state.get("profile", ""), "prompt_hash": state.get("prompt_hash", "")}

    def rename(self, value: str, title: str, expected_title: str) -> dict:
        folder = self.folder(value)
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200 or any(ord(c) < 32 for c in title):
            raise ValueError("會議名稱需為 1–200 個字，不可含換行或控制字元。")
        with meeting_lock(folder):
            state = read_json(folder / STATE_NAME)
            current = self.row(folder)["title"]
            if current != expected_title:
                raise ValueError("會議名稱已在別處更新，請重新開啟編輯。")
            state["title"] = title.strip()
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder)}

    def save_edit(self, value: str, kind: str, token: str, *, text=None, cues=None) -> dict:
        if kind not in {"raw", "prepared", "corrected", "cleaned", "srt"}:
            raise ValueError("不支援的訂正類型。")
        folder = self.folder(value)
        with meeting_lock(folder):
            state = read_json(folder / STATE_NAME)
            base_paths = self.paths(folder)
            paths = self.effective(folder, state)
            if token != edit_token(paths, state):
                raise ValueError("檔案已有新版本，尚未覆寫任何內容。請先保留你的修改，再重新載入編輯。")
            if not paths[kind].is_file():
                raise ValueError("此階段尚未有可訂正的稿件。")
            before = paths[kind].read_text(encoding="utf-8")
            if kind == "srt":
                if text is not None:
                    raise ValueError("時間軸只能提交逐段字幕文字，不能提交完整 SRT。")
                text = revise_srt(before, cues)
            elif not isinstance(text, str) or not text.strip() or "\x00" in text:
                raise ValueError("訂正稿不可空白，也不可含 NUL 字元。")
            if text == before:
                return {"meeting": self.row(folder), "kind": kind, "changed": False}
            target = "corrected" if kind in {"raw", "prepared", "corrected"} else kind
            store_revision(folder, base_paths, state, target, text, kind)
            state["error"] = ""
            if target == "cleaned":
                state["quality"] = self.quality_result(self.effective(folder, state), state)
                state["quality"]["origin"] = "manual_edit"
                state["status"] = "review"
                self._write_job_status(self._stage_record(state, "notes"), "stale")
            else:
                if state.get("handoff"):
                    state["handoff"]["status"] = "stale"
                self._write_job_status(self._clean_record(state), "stale")
                self._write_job_status(self._stage_record(state, "notes"), "stale")
                if state.get("quality"):
                    state["quality"]["status"] = "stale"
                state["status"] = "prepared"
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder), "kind": target, "changed": True,
                "warning": "清洗稿縮短超過 20%，請檢查是否遺漏內容。" if state.get("quality", {}).get("status") == "failed" else ""}

    def meetings(self) -> dict:
        rows, warnings = [], []
        if self.root.is_dir():
            for folder in sorted(self.root.iterdir(), reverse=True):
                # .llm_jobs 沒有 source_meta 或 *_transcription.txt，不會被當成一場會議（PR #13）。
                if folder.is_dir() and ((folder / "source_meta.json").exists() or list(folder.glob("*_transcription.txt"))):
                    try:
                        rows.append(self.row(folder))
                    except (ValueError, OSError, UnicodeError, json.JSONDecodeError) as exc:
                        warnings.append(f"{folder.name}: {exc}")
        return {"meetings": rows, "warnings": warnings}

    def list_jobs(self, *, stage=None, status=None, folder=None, include_archive=False) -> dict:
        """以唯讀方式列出 inbox（及選擇性的 archive）工作。

        這裡刻意不呼叫 ``_job_dirs``、``prepare`` 或任何會取得 meeting lock
        的方法；工作目錄不存在時，直接回傳空清單。
        """
        if stage is not None and stage not in {"clean", "notes"}:
            raise ValueError("stage 必須是 clean 或 notes。")
        statuses = self._list_job_statuses(status)
        if folder is not None:
            if not isinstance(folder, str) or not folder.strip():
                raise ValueError("folder 必須是非空字串。")
            folder_path = self.folder(folder)
            folder_value = str(folder_path)
        else:
            folder_value = None
        if not isinstance(include_archive, bool):
            raise ValueError("include_archive 必須是布林值。")

        jobs_root = self.root / ".llm_jobs"
        inbox = jobs_root / "inbox"
        locations = [(inbox, "inbox")]
        if include_archive:
            locations.append((jobs_root / "archive", "archive"))
        jobs, invalid = [], []
        for directory, location in locations:
            # glob/iterdir 都是唯讀；不存在的目錄代表目前沒有工作。
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.json")):
                try:
                    job = json.loads(path.read_text(encoding="utf-8"))
                    self._validate_list_job(job)
                    if stage is not None and job["stage"] != stage:
                        continue
                    if statuses is not None and job["status"] not in statuses:
                        continue
                    if folder_value is not None and job["meeting_dir"] != folder_value:
                        continue
                    jobs.append(self._job_listing(job, path, location))
                except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                    invalid.append({"job_path": str(path), "error": str(exc)})
        jobs.sort(key=lambda item: (item["_created_at"], item["job_id"]))
        for item in jobs:
            item.pop("_created_at", None)
        return {"jobs": jobs, "invalid": invalid, "root": str(self.root)}

    @staticmethod
    def _list_job_statuses(value):
        allowed = {"queued", "running", "done", "failed", "stale", "imported"}
        if value is None:
            return None
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            values = value
        else:
            raise ValueError("status 必須是字串或字串清單。")
        if not values or any(item not in allowed for item in values):
            raise ValueError("status 含有不支援的值；可用 queued、running、done、failed、stale、imported。")
        return set(values)

    @staticmethod
    def _validate_list_job(job):
        if not isinstance(job, dict):
            raise ValueError("工作 JSON 必須是物件。")
        required = ("job_id", "stage", "status", "created_at", "meeting_dir", "meeting_title",
                    "inputs", "expected_output")
        missing = [key for key in required if key not in job]
        if missing:
            raise ValueError("工作缺少欄位：" + "、".join(missing) + "。")
        if not isinstance(job["job_id"], str) or not job["job_id"]:
            raise ValueError("job_id 必須是非空字串。")
        if job["stage"] not in {"clean", "notes"}:
            raise ValueError("stage 必須是 clean 或 notes。")
        if not isinstance(job["status"], str):
            raise ValueError("status 必須是字串。")
        if job["status"] not in {"queued", "running", "done", "failed", "stale", "imported"}:
            raise ValueError("status 不是契約支援的值。")
        if not isinstance(job["created_at"], str):
            raise ValueError("created_at 必須是 ISO 時間字串。")
        try:
            datetime.fromisoformat(job["created_at"])
        except ValueError as exc:
            raise ValueError("created_at 不是有效的 ISO 時間字串。") from exc
        if not isinstance(job["meeting_dir"], str) or not isinstance(job["meeting_title"], str):
            raise ValueError("meeting_dir 與 meeting_title 必須是字串。")
        profile = job.get("profile")
        if ((job["stage"] == "clean" or profile is not None) and
                (not isinstance(profile, dict) or not isinstance(profile.get("key"), str)
                 or not isinstance(profile.get("path"), str) or not isinstance(profile.get("sha256"), str))):
            raise ValueError("profile 必須含有 key、path 與 sha256。")
        fmt = job.get("notes_format")
        if fmt is not None and (not isinstance(fmt, dict) or any(not isinstance(fmt.get(key), str)
                                                                    for key in ("key", "label", "path", "sha256"))):
            raise ValueError("notes_format 必須含有 key、label、path 與 sha256。")
        inputs = job["inputs"]
        if not isinstance(inputs, dict):
            raise ValueError("inputs 必須是物件。")
        input_key = "transcript" if job["stage"] == "clean" else "cleaned"
        main_input = inputs.get(input_key)
        if (not isinstance(main_input, dict) or not isinstance(main_input.get("path"), str)
                or not isinstance(main_input.get("sha256"), str)):
            raise ValueError(f"inputs.{input_key} 必須含有 path 與 sha256。")
        expected = job["expected_output"]
        if not isinstance(expected, dict) or not isinstance(expected.get("result_path"), str):
            raise ValueError("expected_output 必須含有 result_path。")

    @staticmethod
    def _list_file_hash(path: Path) -> str:
        return file_sha256(path) if path.is_file() else ""

    def _job_listing(self, job: dict, path: Path, location: str) -> dict:
        input_key = "transcript" if job["stage"] == "clean" else "cleaned"
        main_input = job["inputs"][input_key]
        updated_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
        stale, stale_detail = self._list_job_stale_info(job)
        result_path = Path(job["expected_output"]["result_path"])
        created_at = datetime.fromisoformat(job["created_at"])
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=recording_timezone())
        return {
            "job_id": job["job_id"], "stage": job["stage"], "status": job["status"],
            "job_path": str(path), "location": location, "meeting_dir": job["meeting_dir"],
            "meeting_title": job["meeting_title"],
            "profile": ({"key": job["profile"]["key"], "sha256": job["profile"]["sha256"]}
                        if job.get("profile") else None),
            "notes_format": job.get("notes_format") or {"key": "auto"},
            "input": {"path": main_input["path"], "sha256": main_input["sha256"]},
            "input_path": main_input["path"], "input_sha256": main_input["sha256"],
            "expected_output": job["expected_output"], "result_ready": result_path.is_file(),
            "created_at": job["created_at"], "updated_at": updated_at,
            "stale": bool(stale), "stale_reasons": stale, "stale_detail": stale_detail,
            "_created_at": created_at,
        }

    def _list_job_stale(self, job: dict) -> list[str]:
        return self._list_job_stale_info(job)[0]

    def _list_job_stale_info(self, job: dict) -> tuple[list[str], str | None]:
        reasons = ["status"] if job["status"] == "stale" else []
        folder = Path(job["meeting_dir"]).expanduser().resolve()
        if not folder.is_dir():
            return list(dict.fromkeys(reasons + ["meeting_dir"])), None
        stale_detail = None
        try:
            state = read_json(folder / STATE_NAME)
            paths = self.effective(folder, state)
            profile = job.get("profile") or {}
            profile_path = Path(profile.get("path", ""))
            profile_sha = self._list_file_hash(profile_path) if profile else ""
            if job["stage"] == "clean":
                reasons.extend(stale_reasons(
                    job, transcript_sha256=self._list_file_hash(paths["input"]),
                    srt_sha256=self._list_file_hash(paths["srt"]),
                    profile_sha256=profile_sha, profile_path=str(profile_path),
                ))
                if not paths["input"].is_file() and "transcript" not in reasons:
                    reasons.append("transcript")
            else:
                current = self._list_file_hash(paths["cleaned"])
                recorded = job["inputs"]["cleaned"].get("sha256")
                if current != recorded:
                    reasons.append("cleaned")
            if profile and (profile_sha != profile.get("sha256") or not profile_path.is_file()):
                reasons.append("profile")
            if job["stage"] == "notes" and "notes_profile" in state and (state["notes_profile"] or "") != profile.get("key", ""):
                reasons.append("profile")
            if job["stage"] == "notes" and isinstance(job.get("notes_format"), dict):
                fmt = job["notes_format"]
                try:
                    current_format = notes_formats.resolve_format(fmt.get("key"))
                except (OSError, ValueError):
                    current_format = None
                if (current_format is None or current_format["sha256"] != fmt.get("sha256") or
                        current_format["path"] != fmt.get("path") or
                        (state.get("notes_format") or "auto") != fmt.get("key")):
                    reasons.append("notes_format")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            reasons.append("meeting_files")
            stale_detail = str(exc) or exc.__class__.__name__
        return list(dict.fromkeys(reasons)), stale_detail

    def inspect_audio(self, value: str, *, name_hint: str | None = None,
                      mtime_hint: float | None = None) -> dict:
        path = Path(value).expanduser().resolve()
        if not path.exists():
            raise ValueError("找不到檔案，請確認音檔路徑是否正確。")
        if not path.is_file():
            raise ValueError("找不到檔案，請選擇音訊檔而不是資料夾。")
        if path.suffix.lower() not in AUDIO_EXTENSIONS:
            raise ValueError("請選擇 m4a、wav、mp3 或其他支援的音訊檔。")
        self._reject_unusable_audio(path)
        from scripts.organize_recording import parse_standard_prefix
        display_name = Path(name_hint).stem if name_hint else path.stem
        detected = parse_standard_prefix(display_name)
        tzinfo = recording_timezone()
        date = detected.value.replace(tzinfo=tzinfo) if detected else None
        source = "檔名" if date else "檔案時間（請確認是否為錄音時間）"
        if date is None:
            try:
                result = subprocess.run([str(find_executable("ffprobe", settings=self.settings)), "-v", "error", "-show_entries", "format_tags=creation_time",
                                         "-of", "json", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=True,
                                        **subprocess_window_flags())
                value = json.loads(result.stdout).get("format", {}).get("tags", {}).get("creation_time")
                if value:
                    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    date = date.replace(tzinfo=tzinfo) if date.tzinfo is None else date.astimezone(tzinfo)
                    source = "音訊 metadata"
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        if date is None:
            if mtime_hint is not None:
                date = datetime.fromtimestamp(mtime_hint, tzinfo)
                source = "原檔修改時間（請確認是否為錄音時間）"
            else:
                stat = path.stat()
                date = datetime.fromtimestamp(getattr(stat, "st_birthtime", stat.st_mtime), tzinfo)
        return {"path": str(path), "title": display_name, "meeting_time": date.strftime("%Y-%m-%d %H:%M"),
                "time_source": source}

    def _reject_unusable_audio(self, path: Path) -> None:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ValueError("找不到檔案，請確認音檔路徑是否正確。") from exc
        if size <= 0:
            raise ValueError("這個音檔是空的，請重新選擇有內容的錄音檔。")
        try:
            probe = find_executable("ffprobe", settings=self.settings)
        except (FileNotFoundError, OSError, ValueError):
            return
        try:
            result = subprocess.run(
                [str(probe), "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=codec_type", "-of", "json", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, check=False, **subprocess_window_flags(),
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if getattr(result, "returncode", 0) not in (0, None):
            raise ValueError("這個音檔無法讀取或已損壞，請重新選擇有效的音訊檔。")
        stdout = getattr(result, "stdout", "") or ""
        try:
            payload = json.loads(stdout) if str(stdout).strip() else {}
        except json.JSONDecodeError:
            return
        streams = payload.get("streams") if isinstance(payload, dict) else None
        if isinstance(streams, list) and not any(
                isinstance(item, dict) and item.get("codec_type") == "audio" for item in streams):
            raise ValueError("這個音檔無法讀取或已損壞，請重新選擇有效的音訊檔。")

    def _legacy_audio_file(self, meta: dict) -> Path | None:
        candidates: list[Path] = []
        audio_path = meta.get("audio_path_for_core")
        if isinstance(audio_path, str) and audio_path:
            candidates.append(Path(audio_path))
        original = meta.get("source_original_path")
        if isinstance(original, str) and original:
            candidates.append(Path(original))
        seen: set[Path] = set()
        for candidate in candidates:
            try:
                resolved = candidate.expanduser()
                if resolved in seen or resolved.is_symlink() or not resolved.is_file():
                    continue
                seen.add(resolved)
                return resolved
            except OSError:
                continue
        return None

    def _remember_audio_hash(self, folder: Path, audio_sha256: str) -> None:
        """Best-effort write-back for old meetings. Failures must not block import."""
        meta_path = folder / "source_meta.json"
        try:
            if meta_path.is_symlink() or not meta_path.is_file():
                return
            meta = read_json(meta_path)
            if not isinstance(meta, dict):
                return
            recorded = meta.get("audio_sha256")
            if isinstance(recorded, str) and re.fullmatch(r"[0-9a-f]{64}", recorded):
                return
            meta["audio_sha256"] = audio_sha256
            atomic_json(meta_path, meta)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
            return

    def _meeting_audio_hash(self, folder: Path, *, expected_size: int | None = None) -> str:
        """Return the stored or computed audio hash. Missing hashes stay compatible with old meetings."""
        try:
            meta = read_json(folder / "source_meta.json")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
            return ""
        if not isinstance(meta, dict):
            return ""
        recorded = meta.get("audio_sha256")
        if isinstance(recorded, str) and re.fullmatch(r"[0-9a-f]{64}", recorded):
            return recorded
        audio = self._legacy_audio_file(meta)
        if audio is None:
            return ""
        try:
            if expected_size is not None and audio.stat().st_size != expected_size:
                return ""
            value = cached_digest(audio)
        except OSError:
            return ""
        self._remember_audio_hash(folder, value)
        return value

    def _existing_meeting_for_audio(self, audio_sha256: str, source_size: int | None = None) -> dict | None:
        if not audio_sha256 or not self.root.is_dir():
            return None
        for folder in sorted(self.root.iterdir()):
            if not folder.is_dir() or folder.is_symlink():
                continue
            if not ((folder / "source_meta.json").exists() or list(folder.glob("*_transcription.txt"))):
                continue
            if self._meeting_audio_hash(folder, expected_size=source_size) != audio_sha256:
                continue
            try:
                return self.row(folder)
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                return {"id": str(folder), "title": folder.name}
        return None

    def import_audio(self, path: str, title: str, meeting_time: str) -> dict:
        source = Path(self.inspect_audio(path)["path"])
        date = datetime.strptime(meeting_time, "%Y-%m-%d %H:%M").replace(tzinfo=recording_timezone())
        if not title.strip():
            raise ValueError("請輸入會議名稱。")
        audio_sha256 = digest(source)
        existing = self._existing_meeting_for_audio(audio_sha256, source.stat().st_size)
        if existing is not None:
            raise DuplicateImportError(existing)
        plan = plan_workspace(self.root, SourceDescriptor(SourceKind.MANAGED_IMPORT, source,
                              title.strip() + source.suffix), date)
        try:
            workspace = create_workspace(plan)
        except WorkspaceError as exc:
            if isinstance(exc.cause, OSError) and exc.cause.errno == errno.ENOSPC:
                raise ValueError("會議資料夾空間不足，請清出空間後重試。") from exc
            if exc.stage == WorkspaceStage.CHECK_CONFLICTS and plan.workspace_dir.is_dir():
                logger.warning("匯入遇到既有產物：%s", exc)
                try:
                    meeting = self.row(plan.workspace_dir)
                except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                    meeting = {"id": str(plan.workspace_dir), "title": plan.workspace_dir.name}
                raise DuplicateImportError(meeting) from exc
            raise
        meta_path = workspace.workspace_dir / "source_meta.json"
        meta = read_json(meta_path)
        if isinstance(meta, dict):
            meta["audio_sha256"] = audio_sha256
            atomic_json(meta_path, meta)
        atomic_json(workspace.workspace_dir / STATE_NAME, {
            "schema_version": 1, "title": title.strip(), "status": "imported", "attempts": [],
        })
        return {"meeting": self.row(workspace.workspace_dir)}

    def prepare(self, folder: Path) -> dict[str, Path]:
        paths = self.paths(folder)
        raw, prepared = paths["raw"], paths["prepared"]
        if not raw.is_file() or not raw.read_text(encoding="utf-8").strip():
            raise ValueError("原始逐字稿不存在或是空白，請先轉錄。")
        manifest_path = prepared.with_suffix(".txt.manifest.json")
        if prepared.exists():
            manifest = read_json(manifest_path)
            if manifest.get("source_sha256") != digest(raw) or manifest.get("output_sha256") != digest(prepared):
                raise ValueError("預清洗稿與來源／manifest 不一致。請先保留並檢查既有檔案，工具不會覆寫。")
        else:
            stem = raw.name.removesuffix("_transcription.txt")
            language = transcription_language(folder, stem, self.settings.get("language", "auto"))
            prepare_file(raw, prepared, language=language)
        return paths

    def process(self, value: str, cancellation=None, progress=lambda value: None, *, retranscribe=False) -> dict:
        validate_model_language(self.settings["model"], self.settings["language"])
        folder = self.folder(value)
        with meeting_lock(folder):
            state = read_json(folder / STATE_NAME)
            if retranscribe:
                if not self.paths(folder)["raw"].is_file():
                    raise ValueError("這場會議還沒有逐字稿，請直接開始轉錄。")
                self.require_model()
                missing = [item["name"] for item in self.environment()["checks"] if not item["ok"]]
                if missing:
                    raise ValueError("缺少：" + "、".join(missing) + "。請到設定確認路徑與模型。")
                backup = self._backup_transcription(folder, state)
            else:
                backup = None
            state.update(status="running", error="")
            language = self.settings["language"]
            attempt = {"started_at": local_timestamp(), "model": self.settings["model"], "language": language}
            state.setdefault("attempts", []).append(attempt)
            atomic_json(folder / STATE_NAME, state)
            try:
                paths = self.paths(folder)
                if not paths["raw"].exists():
                    missing = [item["name"] for item in self.environment()["checks"] if not item["ok"]]
                    if missing:
                        raise ValueError("缺少：" + "、".join(missing) + "。請到設定確認路徑與模型。")
                    meta = read_json(folder / "source_meta.json")
                    root = Path(self.settings["whisper_root"]).expanduser()
                    whisper_cli = find_executable("whisper-cli", settings=self.settings, whisper_root=root)
                    gpu_cli = package_folder() / "whisper-cli.exe" if selected_backend(
                        self.settings.get("accelerator", "auto")) == "gpu" else None
                    attempt["backend"] = "GPU（NVIDIA CUDA）" if gpu_cli else default_transcription_backend_label()
                    progress({"stage": "transcribe", "status": "backend", "message": attempt["backend"]})
                    transcriptions_active(1)
                    try:
                        result = transcribe(TranscribeRequest(
                        audio_path=Path(meta["audio_path_for_core"]), language=language, model=self.settings["model"],
                        model_path=root / f"models/ggml-{self.settings['model']}.bin", whisper_cli=whisper_cli,
                        threads=int(self.settings["threads"] or default_whisper_threads()), output_dir=folder, stem=meta["safe_stem"],
                        ffmpeg=find_executable("ffmpeg", settings=self.settings) or Path("ffmpeg"),
                        outputs=frozenset({ArtifactKind.TXT, ArtifactKind.SRT, ArtifactKind.JSON}),
                        gpu_whisper_cli=gpu_cli,
                        ), cancellation=cancellation,
                            on_progress=lambda event: progress(_transcription_progress_payload(event)))
                    finally:
                        transcriptions_active(-1)
                    attempt["backend"] = result.backend
                    attempt["result_language"] = transcription_language(folder, meta["safe_stem"], language)
                    progress({"stage": "transcribe", "status": "backend", "message": result.backend})
                    state["warnings"] = list(result.warnings)
                if cancellation:
                    cancellation.throw_if_cancelled("preclean")
                progress({"stage": "preclean", "status": "started"})
                paths = self.prepare(folder)
                state.update(status="prepared", raw_hash=digest(paths["raw"]), prepared_hash=digest(paths["prepared"]))
                attempt["outcome"] = "completed"
            except Exception as exc:
                state.update(status="cancelled" if isinstance(exc, OperationCancelled) else "failed",
                             error=transcription_error_message(exc))
                attempt["outcome"] = state["status"]
                raise
            finally:
                attempt["finished_at"] = local_timestamp()
                atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder), "backup": str(backup) if backup else None,
                "backend": attempt.get("backend", "CPU"),
                "language": attempt.get("result_language", language),
                "files": {key: str(paths[key]) for key in ("raw", "srt") if paths[key].is_file()}}

    def handoff(self, value: str, profile: str | None = None, summary: bool = False,
                notes_format: str | None = None) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            self.prepare(folder)
            paths = self.effective(folder)
            profiles = load_prompt_profiles()
            if not profile and not summary:
                profile = BUILTIN_PROFILE_KEY
            if summary and profile == BUILTIN_PROFILE_KEY:
                profile = ""
            if profile and (profile not in profiles or profile == "new"):
                raise ValueError("尚未設定或選擇提示詞；請先在本機提示詞目錄新增筆記。")
            selected = profiles.get(profile) if profile else None
            note_path = selected.get("local_path") if selected else None
            if profile and (not note_path or not Path(note_path).is_file()):
                raise ValueError("此提示詞尚未同步到本機，請先同步提示詞筆記。")
            state = read_json(folder / STATE_NAME)
            note = Path(note_path) if note_path else None
            if summary:
                if not self.row(folder)["reviewed"]:
                    raise ValueError("請先匯入清洗稿並完成內容檢查。")
                result = self._create_notes_job(folder, state, paths, profile, note, notes_format)
                state["error"] = ""
                atomic_json(folder / STATE_NAME, state)
                meeting = self.row(folder)
                return {**result, "meeting": meeting,
                        "agent_instruction": self._notes_agent_instruction(meeting["title"], result)}
            state.update(profile=profile, prompt_hash=digest(note))
            state.setdefault("notes_profile", "")
            inbox, outbox = self._job_dirs()
            job_id = new_clean_job_id()
            try:
                segments = write_job_segments(paths["srt"], inbox / job_id, outbox / job_id)
            except SegmentationError as exc:
                raise ValueError(str(exc)) from exc
            document = build_clean_job(
                job_id=job_id, meeting_dir=folder, meeting_title=self.row(folder)["title"],
                profile_key=profile, profile_path=note, paths=paths, outbox_dir=outbox,
                created_at=local_timestamp(), segments=segments,
            )
            # 先完成切段與 job 內容，再封存上一份。切段失敗時上一份仍留在 inbox（PR #13）。
            self._retire_previous_clean_job(state)
            job_path = inbox / f"{job_id}.json"
            atomic_json(job_path, document)
            body = paths["input"]
            state["handoff"] = {"input_hash": digest(body), "raw_hash": digest(paths["raw"]),
                                "timeline_hash": file_hash(paths["srt"]), "status": "ready", "input_path": str(body),
                                "profile": profile, "prompt_hash": state["prompt_hash"], "packet": str(job_path)}
            state.setdefault("handoffs", {})["clean"] = {
                "job_id": job_id, "status": "queued", "job_path": str(job_path),
                "contract_sha256": contract_digest(document),
            }
            if state.get("status") not in {"failed", "cancelled", "running"}:
                state["error"] = ""
            atomic_json(folder / STATE_NAME, state)
            files = [str(job_path), str(body), segments["manifest_path"]]
            if paths["srt"].is_file():
                files.append(str(paths["srt"]))
            vocab = document["inputs"]["vocab"]
            if vocab:
                files.append(vocab["path"])
            meeting = self.row(folder)
            return {"text": str(job_path), "path": str(job_path), "files": files,
                    "job_id": job_id, "profile": profile, "builtin_default": profile == BUILTIN_PROFILE_KEY,
                    "meeting": meeting,
                    "agent_instruction": agent_instruction(meeting["title"], job_id, str(job_path))}

    def _create_notes_job(self, folder: Path, state: dict, paths: dict[str, Path],
                          profile_key: str | None = None, profile_path: Path | None = None,
                          format_key: str | None = None) -> dict:
        """建立或重用目前有效清洗稿的 notes job；呼叫者負責持久化 state。"""
        cleaned = paths["cleaned"]
        if not cleaned.is_file():
            raise ValueError("找不到目前生效的清洗稿。")
        cleaned_hash = file_sha256(cleaned)
        format_info = notes_formats.resolve_format(format_key or state.get("notes_format") or "auto")
        profile_key = profile_key if profile_key is not None else state.get("notes_profile", state.get("profile"))
        if profile_key == BUILTIN_PROFILE_KEY:
            profile_key = None
        if not profile_key:
            profile_key = None
        profiles = load_prompt_profiles()
        selected = profiles.get(profile_key) if profile_key else None
        if profile_key and not isinstance(selected, dict):
            raise ValueError("找不到背景提示詞，請重新選擇。")
        note = profile_path or (Path(selected.get("local_path", "")) if selected else None)
        if profile_key and (note is None or not note.is_file()):
            raise ValueError("此提示詞尚未同步到本機，無法建立會議記錄工作。")
        profile_sha256 = file_sha256(note) if note else None

        candidates = self._find_notes_jobs(folder, cleaned_hash)
        for job, job_path in candidates:
            job_profile = job.get("profile") if isinstance(job.get("profile"), dict) else {}
            same_profile = (job_profile.get("key") == profile_key
                            and job_profile.get("sha256") == profile_sha256)
            job_format = job.get("notes_format") or {"key": "auto"}
            same_format = (job_format.get("key") == format_info["key"] and
                           (job_format.get("sha256") == format_info["sha256"] if job.get("notes_format") else True))
            if same_profile and same_format:
                state.update(notes_format=format_info["key"], notes_profile=profile_key)
                state.setdefault("handoffs", {})["notes"] = {
                    "job_id": job["job_id"], "status": job.get("status", "queued"),
                    "job_path": str(job_path), "contract_sha256": contract_digest(job),
                }
                return {"text": str(job_path), "path": str(job_path), "files": [str(job_path), str(cleaned)],
                        "job_id": job["job_id"], "deduplicated": True}
            if job.get("status") == "running":
                raise ValueError("目前清洗稿已有不同格式或背景提示詞的會議記錄工作正在執行，請等待完成後再切換。")
            if job.get("status") == "queued":
                self._archive_notes_candidate(state, job_path, "stale")

        specification = self.repo / "docs" / "meeting-summary-spec.md"
        if not specification.is_file():
            raise ValueError("找不到會議記錄規格。")
        state.update(notes_format=format_info["key"], notes_profile=profile_key)
        self._retire_previous_notes_job(state)
        inbox, outbox = self._job_dirs()
        job_id = new_notes_job_id()
        document = build_notes_job(
            job_id=job_id, meeting_dir=folder, meeting_title=self.row(folder)["title"],
            profile_key=profile_key, profile_path=note, cleaned_path=cleaned,
            notes_format=format_info,
            specification_path=specification, outbox_dir=outbox,
            created_at=local_timestamp(), vocab_path=folder / "meeting_vocab.md",
        )
        job_path = inbox / f"{job_id}.json"
        atomic_json(job_path, document)
        state.setdefault("handoffs", {})["notes"] = {
            "job_id": job_id, "status": "queued", "job_path": str(job_path),
            "contract_sha256": contract_digest(document),
        }
        return {"text": str(job_path), "path": str(job_path), "files": [
            str(job_path), str(cleaned), str(specification),
            format_info["path"],
        ], "job_id": job_id, "deduplicated": False}

    def _notes_agent_instruction(self, title: str, result: dict) -> str:
        job = read_json(Path(result["path"]))
        fmt = job.get("notes_format") or notes_formats.resolve_format("auto")
        profile = job.get("profile")
        background = f"背景提示詞：{profile['path']}" if profile else "背景提示詞：不使用"
        return (agent_instruction(title, result["job_id"], result["path"], True) +
                f"\n會議記錄格式：{fmt['label']}，說明見 {fmt['path']}\n{background}")

    def _find_notes_jobs(self, folder: Path, cleaned_hash: str) -> list[tuple[dict, Path]]:
        """找出同一會議、同一清洗稿 hash 且仍可處理的 notes jobs。"""
        root = self.root / ".llm_jobs"
        candidates = []
        record = self._stage_record(read_json(folder / STATE_NAME), "notes")
        if record and record.get("job_path"):
            candidates.append(Path(record["job_path"]))
        candidates.extend(sorted((root / "inbox").glob("notes-*.json")))
        candidates.extend(sorted((root / "archive").glob("notes-*.json")))
        seen = set()
        matches = []
        for path in candidates:
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            try:
                job = read_json(path)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(job, dict) or job.get("stage") != "notes":
                continue
            if job.get("meeting_dir") != str(folder.resolve()) or job.get("status") not in {"queued", "running", "done"}:
                continue
            recorded = (job.get("inputs", {}).get("cleaned") or {}).get("sha256")
            if recorded == cleaned_hash:
                matches.append((job, path))
        return matches

    def _archive_notes_candidate(self, state: dict, path: Path, status: str) -> None:
        """將 profile 不同的 queued notes job 以 stale 狀態封存。"""
        record = self._stage_record(state, "notes")
        if record and Path(record.get("job_path", "")).resolve() == path.resolve():
            self._archive_job(state, status, "notes")
            return
        if not path.is_file():
            return
        try:
            job = read_json(path)
        except (OSError, json.JSONDecodeError):
            job = None
        archive = self.root / ".llm_jobs" / "archive"
        archive.mkdir(parents=True, exist_ok=True)
        destination = archive / path.name
        if job is not None:
            job["status"] = status
            atomic_json(destination, job)
            path.unlink(missing_ok=True)
        else:
            shutil.move(path, destination)

    def _job_dirs(self) -> tuple[Path, Path]:
        root = self.root / ".llm_jobs"
        inbox, outbox, archive = root / "inbox", root / "outbox", root / "archive"
        for path in (inbox, outbox, archive):
            path.mkdir(parents=True, exist_ok=True)
        return inbox, outbox

    def _stage_record(self, state: dict, stage: str) -> dict | None:
        record = state.get("handoffs", {}).get(stage) if isinstance(state.get("handoffs"), dict) else None
        return record if isinstance(record, dict) else None

    def _imported_notes_path(self, folder: Path, state: dict) -> Path | None:
        record = self._stage_record(state, "notes")
        value = state.get("latest_notes_path") or (record.get("draft_path") if record and record.get("status") == "imported" else None)
        if not isinstance(value, str):
            return None
        path = Path(value)
        notes_dir = folder / "meeting_notes"
        if (path.parent != notes_dir or notes_dir.is_symlink() or not path.name.endswith("-notes.md")
                or path.is_symlink() or not path.is_file()):
            return None
        return path

    def _clean_record(self, state: dict) -> dict | None:
        return self._stage_record(state, "clean")

    def _write_job_status(self, record: dict | None, status: str) -> None:
        if not record:
            return
        record["status"] = status
        path = Path(record.get("job_path", ""))
        if path.is_file():
            try:
                job = read_json(path)
            except json.JSONDecodeError:
                return
            if not isinstance(job, dict):
                return
            job["status"] = status
            atomic_json(path, job)

    def _place_exact_text(self, dest: Path, text: str) -> None:
        if dest.is_symlink():
            raise ValueError("會議記錄路徑不可為符號連結。")
        data = text.encode("utf-8")
        if dest.exists():
            if not dest.is_file() or file_sha256(dest) != hashlib.sha256(data).hexdigest():
                raise ValueError("會議記錄檔已存在且內容不同，已停止匯入。")
            return
        exclusive_write_text(dest, text)

    def _archive_clean_job(self, state: dict, status: str) -> None:
        self._archive_job(state, status, "clean")

    def _archive_job(self, state: dict, status: str, stage: str) -> None:
        record = self._stage_record(state, stage)
        if not record:
            return
        path = Path(record.get("job_path", ""))
        if path.is_file():
            try:
                loaded = read_json(path)
            except json.JSONDecodeError:
                loaded = None
            job = loaded if isinstance(loaded, dict) else None
            if path.parent.name == "archive":
                if job is not None:
                    job["status"] = status
                    atomic_json(path, job)
                record["status"] = status
                return
            archive = self.root / ".llm_jobs" / "archive"
            archive.mkdir(parents=True, exist_ok=True)
            source_dir = path.parent / path.stem
            if source_dir.is_dir():
                dest_dir = archive / source_dir.name
                if job is not None:
                    self._retarget_segments(job, source_dir, dest_dir)
                shutil.move(source_dir, dest_dir)
            dest = archive / path.name
            if job is not None:
                job["status"] = status
                atomic_json(dest, job)
                path.unlink(missing_ok=True)
            else:
                shutil.move(path, dest)
            record.update(status=status, job_path=str(dest))
            return
        record["status"] = status

    @staticmethod
    def _retarget_segments(job: dict, source: Path, dest: Path) -> None:
        segments = job.get("segments")
        if not isinstance(segments, dict):
            return

        def swap(value: str) -> str:
            if not isinstance(value, str):
                return value
            path = Path(value)
            try:
                relative = path.resolve().relative_to(source.resolve())
            except ValueError:
                return value
            return str(dest / relative)

        for key in ("directory", "manifest_path"):
            if isinstance(segments.get(key), str):
                segments[key] = swap(segments[key])
        for item in segments.get("items") or []:
            if isinstance(item.get("path"), str):
                item["path"] = swap(item["path"])

    def _retire_previous_clean_job(self, state: dict) -> None:
        record = self._clean_record(state)
        # 已匯入的 job 留在 archive，不被下一份標成 stale（PR #13）。notes 沿用同一規則。
        if not record or record.get("status") == "imported":
            return
        self._archive_clean_job(state, "stale")

    def _retire_previous_notes_job(self, state: dict) -> None:
        record = self._stage_record(state, "notes")
        if not record or record.get("status") == "imported":
            return
        self._archive_job(state, "stale", "notes")

    def _reject_if_handoff_stale(self, folder: Path, state: dict, paths: dict[str, Path]) -> None:
        if not state.get("handoff") and not self._clean_record(state):
            return
        handoff = state.get("handoff", {})
        profile_key = handoff.get("profile") or state.get("profile")
        note = load_prompt_profiles().get(profile_key, {}).get("local_path", "") if profile_key else ""
        prompt_changed = bool(note and handoff.get("prompt_hash") and digest(Path(note)) != handoff["prompt_hash"])
        stale = (handoff.get("status") == "stale" or handoff.get("input_hash") != digest(paths["input"])
                 or handoff.get("raw_hash") != digest(paths["raw"])
                 or ("timeline_hash" in handoff and handoff["timeline_hash"] != file_hash(paths["srt"]))
                 or prompt_changed)
        if not stale:
            return
        if state.get("handoff"):
            state["handoff"]["status"] = "stale"
        self._write_job_status(self._clean_record(state), "stale")
        atomic_json(folder / STATE_NAME, state)
        if prompt_changed:
            raise ValueError("提示詞已變更，請重新建立清洗工作。")
        raise ValueError("請先為目前逐字稿建立 LLM 交接，再匯入對應的結果。")

    def _store_cleaned(self, folder: Path, state: dict, paths: dict[str, Path], text: str, *, revalidate: bool) -> None:
        if not text.strip():
            raise ValueError("清洗稿不可空白。")
        original = paths["input"].read_text(encoding="utf-8")
        reduction = 1 - len(text.strip()) / max(1, len(original.strip()))
        if reduction > .20:
            raise ValueError(f"清洗稿縮短 {reduction:.1%}，超過 20%。請確認是否誤做摘要或遺漏；原檔仍保留在選取的位置。")
        if not revalidate:
            if paths["cleaned"].exists():
                store_revision(folder, self.paths(folder), state, "cleaned", text, "llm_import")
            else:
                exclusive_write_text(paths["cleaned"], text)
        state.update(status="review", quality=self.quality_result(self.effective(folder, state), state))
        state["error"] = ""

    def import_job(self, value: str) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            self.prepare(folder)
            paths = self.effective(folder)
            state = read_json(folder / STATE_NAME)
            record = self._clean_record(state)
            if not record or not record.get("job_id") or not record.get("job_path"):
                raise ValueError("請先建立清洗工作。")
            job_path = Path(record["job_path"])
            if not job_path.is_file():
                raise ValueError("找不到清洗工作檔。請重新建立。")
            try:
                job = ensure_job_shape(read_json(job_path))
            except (json.JSONDecodeError, JobRejected) as exc:
                raise ValueError("清洗工作格式無法辨識。") from exc
            meeting_dir = job.get("meeting_dir")
            if job.get("job_id") != record["job_id"] or not isinstance(meeting_dir, str) or Path(meeting_dir).resolve() != folder:
                raise ValueError("清洗工作與這場會議不符。")
            if job.get("status") in {"failed", "imported"}:
                raise ValueError("這個清洗工作已結束，請重新建立。")
            # 除了 status，輸入路徑與 hash 必須仍是 Desk 建立時的那一份（PR #13）。
            if record.get("contract_sha256") != contract_digest(job):
                raise ValueError("清洗工作內容已被改寫，請重新建立。")
            profile = job.get("profile") if isinstance(job.get("profile"), dict) else {}
            profile_path = profile.get("path") if isinstance(profile.get("path"), str) else ""
            note = Path(profile_path)
            reasons = stale_reasons(
                job, transcript_sha256=file_sha256(paths["input"]) if paths["input"].is_file() else "",
                srt_sha256=file_sha256(paths["srt"]) if paths["srt"].is_file() else "",
                profile_sha256=file_sha256(note) if note.is_file() else "",
                profile_path=str(note) if note.is_file() else "",
            )
            if segment_mismatch(job):
                reasons.append("segments")
            if reasons:
                if state.get("handoff"):
                    state["handoff"]["status"] = "stale"
                self._write_job_status(record, "stale")
                atomic_json(folder / STATE_NAME, state)
                if "profile" in reasons:
                    raise ValueError("提示詞已變更，請重新建立清洗工作。")
                raise ValueError("逐字稿或時間軸已變更，請重新建立清洗工作。")
            _, outbox = self._job_dirs()
            result_path = outbox / f"{job['job_id']}.json"
            if not result_path.is_file():
                raise ValueError("尚未在 outbox 找到這個工作的結果。")
            try:
                result = read_json(result_path)
            except json.JSONDecodeError as exc:
                raise ValueError("結果格式無法辨識。") from exc
            try:
                if isinstance(job.get("segments"), dict):
                    text = merged_segment_text(job, result, outbox)
                else:
                    text = validated_outbox_file(job, result, outbox).read_text(encoding="utf-8-sig")
            except JobRejected as exc:
                if exc.job_status:
                    self._write_job_status(record, exc.job_status)
                    atomic_json(folder / STATE_NAME, state)
                raise
            self._store_cleaned(folder, state, paths, text, revalidate=False)
            self._archive_clean_job(state, "imported")
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder)}

    def import_notes(self, value: str) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            self.prepare(folder)
            paths = self.effective(folder)
            state = read_json(folder / STATE_NAME)
            record = self._stage_record(state, "notes")
            if not record or not record.get("job_id") or not record.get("job_path"):
                raise ValueError("請先建立會議記錄工作。")
            job_path = Path(record["job_path"])
            if not job_path.is_file():
                raise ValueError("找不到會議記錄工作檔。請重新建立。")
            try:
                job = ensure_job_shape(read_json(job_path))
            except (json.JSONDecodeError, JobRejected) as exc:
                raise ValueError("會議記錄工作格式無法辨識。") from exc
            meeting_dir = job.get("meeting_dir")
            if job.get("job_id") != record["job_id"] or not isinstance(meeting_dir, str) or Path(meeting_dir).resolve() != folder:
                raise ValueError("會議記錄工作與這場會議不符。")
            if job.get("status") in {"failed", "imported"} or record.get("status") in {"failed", "imported"}:
                raise ValueError("這個會議記錄工作已結束，請重新建立。")
            if record.get("contract_sha256") != contract_digest(job):
                raise ValueError("會議記錄工作內容已被改寫，請重新建立。")
            cleaned = paths["cleaned"]
            specification = self.repo / "docs" / "meeting-summary-spec.md"
            profile = job.get("profile") if isinstance(job.get("profile"), dict) else {}
            profile_path = profile.get("path") if isinstance(profile.get("path"), str) else ""
            note = Path(profile_path)
            quality = state.get("quality", {})
            confirmed = quality.get("status") == "passed" and self.quality_matches(quality, paths)
            reasons = []
            if not confirmed or not cleaned.is_file() or file_sha256(cleaned) != (job.get("inputs", {}).get("cleaned") or {}).get("sha256"):
                reasons.append("cleaned")
            if not specification.is_file() or file_sha256(specification) != (job.get("inputs", {}).get("specification") or {}).get("sha256"):
                reasons.append("specification")
            if profile and (not note.is_file() or file_sha256(note) != profile.get("sha256")):
                reasons.append("profile")
            if "notes_profile" in state and (state["notes_profile"] or "") != profile.get("key", ""):
                reasons.append("profile")
            fmt = job.get("notes_format")
            if fmt:
                try:
                    current_format = notes_formats.resolve_format(fmt.get("key"))
                    if (current_format["sha256"] != fmt.get("sha256") or
                            current_format["path"] != fmt.get("path") or
                            (state.get("notes_format") or "auto") != fmt.get("key")):
                        reasons.append("notes_format")
                except (OSError, ValueError):
                    reasons.append("notes_format")
            if reasons:
                self._write_job_status(record, "stale")
                atomic_json(folder / STATE_NAME, state)
                if "cleaned" in reasons:
                    raise ValueError("清洗稿已變更或尚未確認，請重新建立會議記錄工作。")
                if "specification" in reasons:
                    raise ValueError("會議記錄規格已變更，請重新建立會議記錄工作。")
                if "notes_format" in reasons:
                    raise ValueError("會議記錄格式已變更，請重新建立會議記錄工作。")
                raise ValueError("提示詞已變更，請重新建立會議記錄工作。")
            _, outbox = self._job_dirs()
            result_path = outbox / f"{job['job_id']}.json"
            if not result_path.is_file():
                raise ValueError("AI 助理尚未產出這個會議記錄工作的結果。請查看或複製「準備會議記錄交接」中的指令，交給 AI 助理完成後再匯入。")
            try:
                result = read_json(result_path)
            except json.JSONDecodeError as exc:
                raise ValueError("結果格式無法辨識。") from exc
            if job.get("notes_format") and isinstance(result.get("notes_format"), dict):
                if any(result["notes_format"].get(key) != job["notes_format"].get(key) for key in ("key", "sha256")):
                    raise ValueError("結果的會議記錄格式與工作不符。")
            cleaned_before = cleaned.read_bytes()
            # notes 匯入不得改寫清洗稿，也不改 clean 的 handoff 狀態（PR #13）。
            try:
                coverage, draft = validated_notes_outputs(job, result, outbox)
            except JobRejected as exc:
                if exc.job_status:
                    self._write_job_status(record, exc.job_status)
                    atomic_json(folder / STATE_NAME, state)
                raise
            if cleaned.read_bytes() != cleaned_before:
                raise ValueError("清洗稿被改動，已停止匯入。")
            notes_dir = folder / "meeting_notes"
            notes_dir.mkdir(exist_ok=True)
            coverage_dest = notes_dir / f"{job['job_id']}-coverage.json"
            draft_dest = notes_dir / f"{job['job_id']}-notes.md"
            # 寫到一半可以重試：既有檔只有 hash 相同才沿用，不覆寫不同內容（PR #13）。
            self._place_exact_text(coverage_dest, coverage.read_text(encoding="utf-8-sig"))
            self._place_exact_text(draft_dest, draft.read_text(encoding="utf-8-sig"))
            if cleaned.read_bytes() != cleaned_before:
                raise ValueError("清洗稿被改動，已停止匯入。")
            self._archive_job(state, "imported", "notes")
            imported = self._stage_record(state, "notes")
            if imported:
                imported.update(coverage_path=str(coverage_dest), draft_path=str(draft_dest))
            state["latest_notes_path"] = str(draft_dest)
            state["error"] = ""
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder), "coverage_path": str(coverage_dest), "draft_path": str(draft_dest)}

    def _cleaned_source_path(self, source: str) -> Path:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("請提供清洗稿 TXT 的本機路徑。")
        try:
            path = Path(source).expanduser().resolve()
        except (OSError, RuntimeError) as exc:
            raise ValueError("找不到清洗稿，請確認路徑指向一份存在的 TXT 檔。") from exc
        if path.is_dir():
            raise ValueError("清洗稿路徑是資料夾，請選擇一份 TXT 檔。")
        if not path.is_file():
            raise ValueError("找不到清洗稿，請確認路徑指向一份存在的 TXT 檔。")
        return path

    def import_cleaned(self, value: str, source: str) -> dict:
        folder = self.folder(value)
        source_path = self._cleaned_source_path(source)
        with meeting_lock(folder):
            self.prepare(folder)
            paths = self.effective(folder)
            try:
                text = source_path.read_text(encoding="utf-8-sig")
            except FileNotFoundError as exc:
                raise ValueError("找不到清洗稿，請確認路徑指向一份存在的 TXT 檔。") from exc
            except IsADirectoryError as exc:
                raise ValueError("清洗稿路徑是資料夾，請選擇一份 TXT 檔。") from exc
            except OSError as exc:
                raise ValueError("無法讀取清洗稿，請確認檔案權限後重試。") from exc
            except UnicodeError as exc:
                raise ValueError("清洗稿必須是 UTF-8 文字檔。") from exc
            revalidate = source_path == paths["cleaned"].resolve()
            state = read_json(folder / STATE_NAME)
            self._reject_if_handoff_stale(folder, state, paths)
            self._store_cleaned(folder, state, paths, text, revalidate=revalidate)
            if not state.get("handoff") and not self._clean_record(state):
                state["cleaned_source"] = "manual"
            atomic_json(folder / STATE_NAME, state)
        return {"meeting": self.row(folder)}

    def review(self, value: str) -> dict:
        folder = self.folder(value)
        with meeting_lock(folder):
            self.prepare(folder)
            paths = self.effective(folder)
            state = read_json(folder / STATE_NAME)
            quality = state.get("quality", {})
            if (quality.get("status") != "pending_review" or not paths["cleaned"].is_file()
                    or not self.quality_matches(quality, paths)):
                raise ValueError("清洗稿沒有有效的匯入檢查，或檔案已變更。請重新確認來源。")
            quality.update(status="passed", reviewed_at=local_timestamp(), reviewer="user")
            state["status"] = "reviewed"
            notes_job_error = ""
            notes_job_skipped = False
            try:
                notes_result = self._create_notes_job(folder, state, paths)
                state["error"] = ""
                next_step = NOTES_JOB_NEXT_STEP
            except Exception as exc:
                notes_result = {"job_id": "", "path": "", "deduplicated": False}
                notes_job_error = f"內容已確認，但自動建立會議記錄工作失敗：{exc}"
                state["error"] = notes_job_error
                next_step = "清洗稿已確認。請檢查會議記錄工作建立失敗的原因後重試。"
            atomic_json(folder / STATE_NAME, state)
        meeting = self.row(folder)
        if notes_result["job_id"]:
            notes_result = {**notes_result, "agent_instruction": self._notes_agent_instruction(meeting["title"], notes_result)}
        return {"meeting": meeting, "notes_job_error": notes_job_error,
                "notes_job": notes_result, "notes_job_skipped": notes_job_skipped,
                "next_step": next_step}

    def preview(self, value: str, kind: str) -> dict:
        if kind not in {"raw", "prepared", "corrected", "cleaned", "srt", "notes"}:
            raise ValueError("不支援的預覽類型。")
        folder = self.folder(value)
        state = read_json(folder / STATE_NAME)
        if kind == "notes":
            path = self._imported_notes_path(folder, state)
            if path is None:
                return {"text": "尚未匯入會議記錄。", "path": "", "editable": False}
            return {"text": path.read_text(encoding="utf-8"), "path": str(path), "editable": False}
        paths = self.effective(folder, state)
        path = paths[kind]
        if not path.is_file():
            return {"text": "此階段尚未產生檔案。", "path": ""}
        text = path.read_text(encoding="utf-8")
        result = {"text": text, "path": str(path), "token": edit_token(paths, state), "editable": True}
        if kind == "srt":
            try:
                result["cues"] = parse_srt(text)
            except ValueError as exc:
                result.update(editable=False, edit_error=str(exc))
        return result


ACTION_REGISTRY = [
    {"name": "help", "summary": "不帶 name 時回傳 actions；帶 name 時回傳該 action 的說明欄位（name、summary、required、optional、returns、read_only、long_running、cancellable）。",
     "required": {}, "optional": {"name": {"type": "string", "default": None}},
     "returns": ["actions", "name", "summary", "required", "optional", "returns", "read_only", "long_running", "cancellable"],
     "read_only": True, "long_running": False, "cancellable": False,
     "handler": "help"},
    {"name": "environment", "summary": "選模型與 GPU 前先呼叫。language／settings.language 是目前設定的轉錄語言（預設 auto 自動偵測）。讀 gpu.detected（有無 NVIDIA）、gpu.package_status（未下載／已安裝／損毀）、gpu.backend（Mac 為 metal，與建議文字的 Metal 一致；Windows 為 gpu 或 cpu；Linux 為 cpu）、gpu.offer、settings.model／accelerator／threads、auto_threads、recommended_model 與 advice。沒有 NVIDIA：選 small，直接轉錄；套件已安裝：直接轉錄；Mac：選 medium，會自動用 Metal；Linux：使用 CPU，不用開啟 GPU 設定頁。只有 NVIDIA 套件未安裝、下載中或損毀時才呼叫 open_settings（section=gpu），請使用者按亮起來的地方操作；調整模型或執行緒時可指定對應 section。",
     "required": {}, "optional": {}, "returns": ["settings", "language", "checks", "profiles", "gpu", "auto_threads", "recommended_model", "advice"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "environment"},
    {"name": "agent_connection", "summary": "唯讀檢查本機 MCP 安裝與最近連線，提供可複製的設定與指令；不透過 MCP。",
     "required": {}, "optional": {}, "returns": ["status", "hint", "dependency_installed", "server_ok", "paths_ok", "last_seen", "config_json", "instruction", "install_command", "first_run"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "agent_connection"},
    {"name": "prompts_info", "summary": "取得本機提示詞目錄與可用提示詞數量（不透過 MCP）。",
     "required": {}, "optional": {}, "returns": ["path", "count"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "prompts_info"},
    {"name": "list_notes_formats", "summary": "列出內建與自訂會議記錄格式。",
     "required": {}, "optional": {}, "returns": ["formats"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "list_notes_formats"},
    {"name": "suggest_notes_format", "summary": "依目前選取格式取得新增或編輯時的預填內容。",
     "required": {}, "optional": {"selected": {"type": "string", "default": "auto"}, "mode": {"type": "string", "default": "create"},
                              "edit_key": {"type": "string", "default": ""}}, "returns": ["name", "key", "description"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "suggest_notes_format"},
    {"name": "normalize_notes_format_key", "summary": "將名稱或代號轉成可用且不重複的代號。",
     "required": {"value": "string"}, "optional": {"original_key": {"type": "string", "default": ""}}, "returns": ["key"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "normalize_notes_format_key"},
    {"name": "save_notes_format", "summary": "新增或更新本機自訂會議記錄格式。",
     "required": {"label": "string", "description": "string"},
     "optional": {"key": {"type": "string", "default": ""}, "mode": {"type": "string", "default": None},
                  "original_key": {"type": "string", "default": None}}, "returns": ["format"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "save_notes_format"},
    {"name": "delete_notes_format", "summary": "刪除本機自訂會議記錄格式。",
     "required": {"key": "string"}, "optional": {}, "returns": ["key", "deleted"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "delete_notes_format"},
    {"name": "select_notes_options", "summary": "記住這場會議的格式與選用背景提示詞。",
     "required": {"folder": "string", "notes_format": "string"}, "optional": {"profile": {"type": "string", "default": ""}},
     "returns": ["meeting"], "read_only": False, "long_running": False, "cancellable": False,
     "handler": "select_notes_options"},
    {"name": "export_prompts", "summary": "預覽提示詞風險後匯出 zip；套用須帶 preview_token，可選全部或排除有警告的提示詞。不覆蓋、不透過 MCP。",
     "required": {"destination": "string"}, "optional": {"dry_run": {"type": "boolean", "default": True},
         "on_warning": {"type": "string", "default": "all"}, "preview_token": {"type": "string", "default": None}},
     "returns": ["destination", "count", "skipped", "warnings", "dry_run", "preview_token"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "export_prompts"},
    {"name": "import_prompts", "summary": "從絕對路徑的 zip 或資料夾預覽後匯入。套用須帶預覽回傳的 preview_token；衝突預設跳過，rename 另存新 key。不透過 MCP。",
     "required": {"source": "string"},
     "optional": {"dry_run": {"type": "boolean", "default": True},
                  "on_conflict": {"type": "string", "default": "skip"},
                  "preview_token": {"type": "string", "default": None}},
     "returns": ["items", "counts", "dry_run", "preview_token", "imported", "planned_count"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "import_prompts"},
    {"name": "create_prompt_template", "summary": "建立通用提示詞範例，重名時自動另存（不透過 MCP）。",
     "required": {}, "optional": {}, "returns": ["key", "path", "title"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "create_prompt_template"},
    {"name": "open_prompts_dir", "summary": "建立並在檔案管理員開啟本機提示詞目錄（不透過 MCP）。",
     "required": {}, "optional": {}, "returns": ["path", "count"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "open_prompts_dir"},
    {"name": "settings", "summary": "儲存並回傳 Meeting Desk 設定。",
     "required": {"settings": "object"}, "optional": {}, "returns": ["settings", "checks", "profiles", "gpu", "auto_threads", "recommended_model", "advice"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "settings"},
    {"name": "settings_root_changed", "summary": "確認會議資料夾位置是否真的改變。",
     "required": {"output_root": "string"}, "optional": {}, "returns": ["changed"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "settings_root_changed"},
    {"name": "list", "summary": "列出會議資料夾與目前處理狀態。",
     "required": {}, "optional": {}, "returns": ["meetings", "warnings"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "list"},
    {"name": "select_raw", "summary": "使用者在會議詳情明確選擇要處理的原始逐字稿；只記錄檔名，不搬移或刪除檔案（不透過 MCP）。",
     "required": {"folder": "string", "filename": "string"}, "optional": {}, "returns": ["meeting"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "select_raw"},
    {"name": "list_jobs", "summary": "唯讀列出 LLM inbox 與可選的 archive 工作。",
     "required": {}, "optional": {"stage": {"type": "string", "default": None}, "status": {"type": "string_or_array", "default": None},
     "folder": {"type": "string", "default": None}, "include_archive": {"type": "boolean", "default": False}},
     "returns": ["jobs", "invalid", "root"], "read_only": True, "long_running": False, "cancellable": False,
     "handler": "list_jobs"},
    {"name": "inspect", "summary": "讀取音訊檔並推測會議時間。",
     "required": {"path": "string"}, "optional": {}, "returns": ["path", "title", "meeting_time", "time_source"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "inspect"},
    {"name": "import", "summary": "將音訊匯入新的會議資料夾。",
     "required": {"path": "string", "title": "string", "meeting_time": "string"}, "optional": {},
     "returns": ["meeting"], "read_only": False, "long_running": False, "cancellable": False, "handler": "import"},
    {"name": "process", "summary": "轉錄音訊並產生預清洗稿。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["meeting", "backend", "files"],
     "read_only": False, "long_running": True, "cancellable": True, "handler": "process"},
    {"name": "retranscribe_warning", "summary": "預覽重新轉錄的備份與警告。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["edited", "cleaned", "message"],
     "read_only": True, "long_running": False, "cancellable": False, "handler": "retranscribe_warning"},
    {"name": "retranscribe", "summary": "備份舊稿後用目前模型重新轉錄。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["meeting", "backup", "backend", "files"],
     "read_only": False, "long_running": True, "cancellable": True, "handler": "retranscribe"},
    {"name": "delete_meeting", "summary": "刪除指定會議的資料夾與內容。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["deleted"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "delete_meeting"},
    {"name": "handoff", "summary": "建立清洗或會議記錄的 LLM 工作。",
     "required": {"folder": "string"}, "optional": {"profile": {"type": "string"}, "summary": {"type": "boolean", "default": False}, "notes_format": {"type": "string", "default": "auto"}},
     "returns": ["path", "text", "meeting", "job_id", "profile", "notes_format", "builtin_default", "deduplicated", "agent_instruction"], "read_only": False,
     "long_running": False, "cancellable": False, "handler": "handoff"},
    {"name": "import_cleaned", "summary": "匯入 LLM 清洗稿並等待人工確認。",
     "required": {"folder": "string", "path": "string"}, "optional": {}, "returns": ["meeting"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "import_cleaned"},
    {"name": "import_job", "summary": "匯入清洗工作完成的 outbox 結果。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["meeting"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "import_job"},
    {"name": "import_notes", "summary": "匯入會議記錄工作產生的 coverage 與草稿。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["meeting", "coverage_path", "draft_path"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "import_notes"},
    {"name": "review", "summary": "人工確認清洗稿；依選定格式自動建立會議記錄工作。",
     "required": {"folder": "string"}, "optional": {}, "returns": ["meeting", "notes_job_error", "notes_job", "notes_job_skipped", "next_step"],
     "read_only": False, "long_running": False, "cancellable": False, "handler": "review"},
    {"name": "preview", "summary": "讀取會議某個階段的稿件預覽與編輯 token。",
     "required": {"folder": "string", "kind": "string"}, "optional": {},
     "returns": ["text", "path", "token", "editable", "cues"], "read_only": True,
     "long_running": False, "cancellable": False, "handler": "preview"},
    {"name": "rename", "summary": "更新會議顯示名稱。",
     "required": {"folder": "string", "title": "string", "expected_title": "string"}, "optional": {},
     "returns": ["meeting"], "read_only": False, "long_running": False, "cancellable": False, "handler": "rename"},
    {"name": "save_edit", "summary": "以 token 儲存稿件或字幕訂正；編輯清洗稿後需重新確認。",
     "required": {"folder": "string", "kind": "string", "token": "string"},
     "optional": {"text": {"type": "string", "default": None}, "cues": {"type": "array", "default": None}},
     "returns": ["meeting", "kind", "changed", "warning"], "read_only": False,
     "long_running": False, "cancellable": False, "handler": "save_edit"},
]


HANDLERS = {
    "list_notes_formats": lambda service, request, cancellation, progress: service.list_notes_formats(),
    "suggest_notes_format": lambda service, request, cancellation, progress: service.suggest_notes_format(
        request.get("selected", "auto"), request.get("mode", "create"), request.get("edit_key", "")),
    "normalize_notes_format_key": lambda service, request, cancellation, progress: service.normalize_notes_format_key(
        request["value"], request.get("original_key", "")),
    "save_notes_format": lambda service, request, cancellation, progress: service.save_notes_format(
        request.get("key", ""), request["label"], request["description"],
        mode=request.get("mode"), original_key=request.get("original_key")),
    "delete_notes_format": lambda service, request, cancellation, progress: service.delete_notes_format(request["key"]),
    "select_notes_options": lambda service, request, cancellation, progress: service.select_notes_options(
        request["folder"], request["notes_format"], request.get("profile", "")),
    "agent_connection": lambda service, request, cancellation, progress: service.agent_connection(),
    "prompts_info": lambda service, request, cancellation, progress: service.prompts_info(),
    "export_prompts": lambda service, request, cancellation, progress: service.export_prompts(
        request["destination"], dry_run=request.get("dry_run", True), on_warning=request.get("on_warning", "all"),
        preview_token=request.get("preview_token")),
    "import_prompts": lambda service, request, cancellation, progress: service.import_prompts(
        request["source"], dry_run=request.get("dry_run", True), on_conflict=request.get("on_conflict", "skip"),
        preview_token=request.get("preview_token")),
    "create_prompt_template": lambda service, request, cancellation, progress: service.create_prompt_template(),
    "open_prompts_dir": lambda service, request, cancellation, progress: service.open_prompts_dir(),
    "environment": lambda service, request, cancellation, progress: service.environment(),
    "settings": lambda service, request, cancellation, progress: service.save_settings(request["settings"]),
    "settings_root_changed": lambda service, request, cancellation, progress: service.settings_root_changed(request["output_root"]),
    "list": lambda service, request, cancellation, progress: service.meetings(),
    "select_raw": lambda service, request, cancellation, progress: service.select_raw(
        request["folder"], request["filename"]),
    "list_jobs": lambda service, request, cancellation, progress: service.list_jobs(
        stage=request.get("stage"), status=request.get("status"), folder=request.get("folder"),
        include_archive=request.get("include_archive", False)),
    "inspect": lambda service, request, cancellation, progress: service.inspect_audio(request["path"]),
    "import": lambda service, request, cancellation, progress: service.import_audio(
        request["path"], request["title"], request["meeting_time"]),
    "process": lambda service, request, cancellation, progress: service.process(
        request["folder"], cancellation, progress),
    "retranscribe_warning": lambda service, request, cancellation, progress: service.retranscribe_warning(request["folder"]),
    "retranscribe": lambda service, request, cancellation, progress: service.process(
        request["folder"], cancellation, progress, retranscribe=True),
    "delete_meeting": lambda service, request, cancellation, progress: service.delete_meeting(request["folder"]),
    "handoff": lambda service, request, cancellation, progress: service.handoff(
        request["folder"], request.get("profile"), request.get("summary", False), request.get("notes_format")),
    "import_cleaned": lambda service, request, cancellation, progress: service.import_cleaned(
        request["folder"], request["path"]),
    "import_job": lambda service, request, cancellation, progress: service.import_job(request["folder"]),
    "import_notes": lambda service, request, cancellation, progress: service.import_notes(request["folder"]),
    "review": lambda service, request, cancellation, progress: service.review(request["folder"]),
    "preview": lambda service, request, cancellation, progress: service.preview(
        request["folder"], request["kind"]),
    "rename": lambda service, request, cancellation, progress: service.rename(
        request["folder"], request["title"], request["expected_title"]),
    "save_edit": lambda service, request, cancellation, progress: service.save_edit(
        request["folder"], request["kind"], request["token"],
        text=request.get("text"), cues=request.get("cues")),
}


def action_help(name=None) -> dict:
    public = [{key: value for key, value in action.items() if key != "handler"} for action in ACTION_REGISTRY]
    if name is not None:
        for action in public:
            if action["name"] == name:
                return action
        raise ValueError(f"找不到 action「{name}」。可用 action：{', '.join(item['name'] for item in public)}。")
    return {"actions": public}


def dispatch(service: DesktopService, request: dict, cancellation=None, progress=lambda value: None) -> dict:
    if not isinstance(request, dict) or "action" not in request:
        raise ValueError("缺少必要參數：action。")
    action = request["action"]
    by_name = {item["name"]: item for item in ACTION_REGISTRY}
    if action not in by_name:
        raise ValueError(f"未知操作「{action}」。可用 action：{', '.join(by_name)}。")
    spec = by_name[action]
    missing = [name for name in spec["required"] if name not in request]
    if missing:
        raise ValueError("缺少必要參數：" + "、".join(missing) + "。")
    if action == "help":
        return action_help(request.get("name"))
    try:
        return HANDLERS[spec["handler"]](service, request, cancellation, progress)
    except KeyError as exc:
        raise RuntimeError(f"未註冊的 action handler：{spec['handler']}。") from exc

"""Optional Windows CUDA runtime, kept outside the installer."""
from __future__ import annotations

import ctypes
import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path

from src.model_download import ModelDownloader, DownloadCancelled, dependencies
from src.platform_support import data_dir, is_macos, is_windows, subprocess_window_flags

REPO = Path(__file__).resolve().parents[1]
_GPU_LOG = re.compile(r"whisper_backend_init_gpu:\s*using\s+CUDA\d+\s+backend", re.I)
_SYSTEM_LOG = re.compile(r"^(?:whisper_backend_init_gpu|ggml_cuda_init|ggml_backend_cuda|CUDA error|LoadLibrary|DLL load failed):?", re.I)
_gpu_unavailable = False
_detect_cache: bool | None = None
_active_transcriptions = 0
_active_lock = threading.Lock()


def transcriptions_active(delta: int = 0) -> bool:
    global _active_transcriptions
    with _active_lock:
        _active_transcriptions += delta
        return _active_transcriptions > 0


def cuda_log_seen(line: str) -> bool:
    return bool(_GPU_LOG.search(line))


def safe_gpu_diagnostic(value: str | None) -> str:
    lines = [line.strip()[:180] for line in (value or "").splitlines() if _SYSTEM_LOG.match(line.strip())]
    return " | ".join(lines[-3:])


def detect_nvidia(*, windows=None, run=subprocess.run, load=None, refresh=False) -> bool:
    global _detect_cache
    if windows is None:
        windows = is_windows()
    if not windows:
        return False
    default_load = load is None
    if load is None:
        load = lambda name: ctypes.WinDLL(name)
    if _detect_cache is not None and not refresh and run is subprocess.run and default_load:
        return _detect_cache
    found = False
    try:
        result = run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
                     capture_output=True, text=True, timeout=3, **subprocess_window_flags())
        found = result.returncode == 0 and bool(result.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    if not found:
        try:
            load("nvcuda.dll")
            found = True
        except (OSError, AttributeError):
            pass
    if run is subprocess.run and default_load:
        _detect_cache = found
    return found


def package_spec(manifest=None):
    return (manifest or dependencies())["cuda_accelerator"]


def package_folder(version=None) -> Path:
    return data_dir(REPO) / "accelerators" / "cuda" / (version or package_spec()["version"])


def package_status(*, spec=None, folder=None) -> str:
    spec = spec or package_spec()
    folder = Path(folder) if folder is not None else package_folder(spec["version"])
    if not folder.exists():
        return "未下載"
    try:
        marker = json.loads((folder / "completed.json").read_text(encoding="utf-8"))
        names = marker["files"]
        if marker["version"] != spec["version"] or not names or "whisper-cli.exe" not in names:
            return "損毀"
        sizes = marker["sizes"]
        if any(not (folder / name).is_file() or (folder / name).is_symlink() or Path(name).name != name
               or (folder / name).stat().st_size != sizes.get(name) for name in names):
            return "損毀"
        if any(not any(fnmatch.fnmatchcase(name, pattern) for pattern in spec["files"]) for name in names):
            return "損毀"
        if any(not any(fnmatch.fnmatchcase(name, pattern) for name in names) for pattern in spec["files"]):
            return "損毀"
        if sum(fnmatch.fnmatchcase(name, "ggml-cpu-*.dll") for name in names) != 9 and spec["version"] == "b5907":
            return "損毀"
        return "已安裝"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "損毀"


def selected_backend(accelerator="auto", *, detected=None, status=None) -> str:
    """Windows 回傳 gpu 或 cpu。Mac 的 whisper-cli 使用 Metal，回傳 metal。Linux 回傳 cpu。"""
    if is_macos() and not is_windows():
        return "metal"
    if detected is None:
        detected = detect_nvidia()
    if status is None:
        status = package_status()
    return "gpu" if accelerator == "auto" and detected and status == "已安裝" and not _gpu_unavailable else "cpu"


def recommended_model(*, windows=None, detected=None) -> str:
    if windows is None:
        windows = is_windows()
    if not windows:
        return "medium"
    if detected is None:
        detected = detect_nvidia()
    return "medium" if detected else "small"


def disable_gpu_for_session():
    global _gpu_unavailable
    _gpu_unavailable = True


class CudaDownloader(ModelDownloader):
    def __init__(self, *, manifest=None, folder=None, **kwargs):
        source = manifest or dependencies()
        spec = source["cuda_accelerator"]
        manifest = {"download_hosts": source["download_hosts"], "models": {"cuda": spec}}
        super().__init__(manifest=manifest, folder=folder or package_folder(spec["version"]).parent, **kwargs)
        self.package = spec
        self._install_complete = False

    def _set(self, **fields):
        if fields.get("status") == "completed" and not self._install_complete:
            fields["status"] = "extracting"
        super()._set(**fields)

    def snapshot(self) -> dict:
        state = super().snapshot()
        archive = self.folder / (self.package["filename"] + ".part")
        try:
            state["partial_bytes"] = archive.stat().st_size if archive.is_file() else 0
        except OSError:
            state["partial_bytes"] = 0
        return state

    def check_space(self, name="cuda", existing=0):
        free = self.disk_usage(self.folder.parent if self.folder.parent.exists() else self.folder.parent.parent).free
        needed = self.package["size"] - existing + self.package["max_unpacked_size"]
        if free < needed:
            raise ValueError("磁碟空間不足。GPU 加速套件下載與解壓約需 2.1 GB 可用空間。")
        return free

    def start(self, name="cuda"):
        if package_status(spec=self.package, folder=self.folder / self.package["version"]) == "已安裝":
            raise ValueError("GPU 加速套件已安裝，無須重複下載。")
        return super().start(name)

    def download(self, name="cuda") -> Path:
        self._install_complete = False
        archive = super().download(name)
        self._set(status="extracting")
        target = self.folder / self.package["version"]
        temporary = Path(tempfile.mkdtemp(prefix=".cuda-", dir=self.folder))
        try:
            self._extract(archive, temporary)
            if self.cancel_event.is_set():
                raise DownloadCancelled()
            if target.exists():
                shutil.rmtree(target)
            os.replace(temporary, target)
            archive.unlink(missing_ok=True)
            (self.folder / (archive.name + ".verified.json")).unlink(missing_ok=True)
            self._install_complete = True
            self._set(status="completed")
            return target
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _extract(self, archive: Path, temporary: Path):
        selected = {}
        total = 0
        with zipfile.ZipFile(archive) as source:
            for info in source.infolist():
                name = info.filename.replace("\\", "/")
                parts = name.split("/")
                if name.startswith("/") or any(part in (".", "..") for part in parts) or re.match(r"^[A-Za-z]:", name) or ("" in parts[:-1]):
                    raise ValueError("GPU 加速套件含有不安全的檔案路徑，已停止解壓。")
                if info.is_dir():
                    continue
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("GPU 加速套件含有不安全的連結，已停止解壓。")
                if len(parts) != 2 or parts[0] != "Release":
                    continue
                filename = parts[1]
                if not any(fnmatch.fnmatchcase(filename, pattern) for pattern in self.package["files"]):
                    continue
                if filename in selected or info.file_size > self.package["max_unpacked_size"]:
                    raise ValueError("GPU 加速套件檔案不完整，請移除後重新下載。")
                selected[filename] = info
                total += info.file_size
                if total > self.package["max_unpacked_size"]:
                    raise ValueError("GPU 加速套件解壓後超過允許大小。")
            if any(not any(fnmatch.fnmatchcase(name, pattern) for name in selected)
                   for pattern in self.package["files"]):
                raise ValueError("GPU 加速套件檔案不完整，請移除後重新下載。")
            if self.package["version"] == "b5907" and sum(fnmatch.fnmatchcase(name, "ggml-cpu-*.dll") for name in selected) != 9:
                raise ValueError("GPU 加速套件檔案不完整，請移除後重新下載。")
            for name, info in selected.items():
                if self.cancel_event.is_set():
                    raise DownloadCancelled()
                with source.open(info) as inp, (temporary / name).open("wb") as out:
                    copied = 0
                    while chunk := inp.read(1024 * 1024):
                        if self.cancel_event.is_set():
                            raise DownloadCancelled()
                        copied += len(chunk)
                        if copied > info.file_size:
                            raise ValueError("GPU 加速套件解壓後超過允許大小。")
                        out.write(chunk)
            (temporary / "completed.json").write_text(json.dumps({"version": self.package["version"],
                "files": sorted(selected), "sizes": {name: info.file_size for name, info in selected.items()}}), encoding="utf-8")

    def remove(self, *, transcription_active=False):
        if transcription_active or transcriptions_active():
            raise ValueError("正在轉錄，請等轉錄結束後再移除 GPU 加速套件。")
        if self.thread and self.thread.is_alive():
            raise ValueError("GPU 加速套件正在下載，請先取消並等待結束。")
        shutil.rmtree(self.folder / self.package["version"], ignore_errors=True)
        archive = self.folder / self.package["filename"]
        archive.unlink(missing_ok=True)
        (self.folder / (archive.name + ".part")).unlink(missing_ok=True)
        (self.folder / (archive.name + ".verified.json")).unlink(missing_ok=True)

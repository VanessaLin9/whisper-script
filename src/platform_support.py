"""Meeting Desk 的跨平台系統邊界。

此模組只使用 Python 標準庫，讓服務層不需要直接依賴作業系統專用 API。
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_EXECUTABLE_ENV = {"whisper-cli": "WHISPER_CLI", "ffmpeg": "FFMPEG", "ffprobe": "FFPROBE"}


def default_whisper_threads() -> int:
    """保留約半數邏輯核心供系統使用，且最多使用八個執行緒。"""
    return min(8, max(1, (os.cpu_count() or 2) // 2))


def safe_console() -> None:
    """Keep Windows console encoding errors from aborting CLI entrypoints."""
    if not is_windows():
        return
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def local_timezone():
    """Return the machine's current local timezone."""
    tzinfo = datetime.now().astimezone().tzinfo
    return timezone.utc if tzinfo is None else tzinfo


def local_timezone_name() -> str:
    """Return a stable label for the machine's current local timezone."""
    now = datetime.now().astimezone()
    key = getattr(now.tzinfo, "key", None)
    if isinstance(key, str) and key:
        return key
    return now.tzname() or "local"


def taipei_timezone():
    """使用 IANA 時區；Windows 無時區資料時採用臺灣現行的 UTC+8。"""
    try:
        return ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8), "Asia/Taipei")


def _expand_path(value: str | Path) -> Path:
    text = str(value)
    userprofile = os.getenv("USERPROFILE", str(Path.home()))
    text = text.replace("%USERPROFILE%", userprofile).replace("%userprofile%", userprofile)
    return Path(text).expanduser()


def is_windows() -> bool:
    return os.name == "nt" or sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def host_platform() -> str:
    """回傳 windows、macos 或 linux。先判斷 Windows，三個平台互斥。"""
    if is_windows():
        return "windows"
    if is_macos():
        return "macos"
    return "linux"


def default_transcription_backend_label() -> str:
    """畫面與 MCP 使用的預設轉錄後端名稱。Windows GPU 路徑會再覆寫。"""
    platform = host_platform()
    if platform == "windows":
        return "CPU"
    if platform == "macos":
        return "Mac（Metal）"
    return "Linux（CPU）"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))


def subprocess_window_flags() -> dict[str, int]:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if is_windows() else {}


def _windows_documents() -> Path:
    from ctypes import wintypes
    # FOLDERID_Documents, expressed as bytes to keep the Windows API boundary local.
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]
    folder = GUID(0xFDD39AD0, 0x238F, 0x46AF,
                  (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
    result = ctypes.c_void_p()
    status = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(result))
    if status != 0:
        raise OSError(status, "無法取得文件資料夾。")
    try:
        return Path(ctypes.wstring_at(result))
    finally:
        ctypes.windll.ole32.CoTaskMemFree(result)


def default_meeting_root() -> Path:
    """回傳不含環境覆寫的預設會議根目錄。"""
    if is_frozen() and is_windows():
        return _windows_documents() / "MeetingRecords"
    return Path.home() / "MeetingRecords"


def documents_dir() -> Path:
    """取得目前使用者的文件資料夾。"""
    return _windows_documents() if is_windows() else Path.home() / "Documents"


def config_dir(repo: Path) -> Path:
    """回傳設定目錄；macOS/Linux 維持 repo 內 `.local`。"""
    configured = os.getenv("WHISPER_SCRIPT_CONFIG_DIR")
    if configured and (not is_frozen() or os.getenv("MEETING_DESK_FORCE_WIZARD") == "1"):
        return _expand_path(configured)
    if is_frozen() and is_macos():
        return Path.home() / "Library" / "Application Support" / "Meeting Desk"
    if is_frozen() and is_windows():
        return Path(os.getenv("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "WhisperScript"
    if is_windows():
        local_settings = repo / ".local" / "desktop_settings.json"
        if local_settings.is_file():
            return local_settings.parent
        return Path(os.getenv("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "WhisperScript"
    return repo / ".local"


def data_dir(repo: Path) -> Path:
    """回傳資料目錄；macOS/Linux 維持 repo 內 `.local`。"""
    configured = os.getenv("WHISPER_SCRIPT_DATA_DIR")
    if configured and (not is_frozen() or os.getenv("MEETING_DESK_FORCE_WIZARD") == "1"):
        return _expand_path(configured)
    if is_frozen() and is_macos():
        return Path.home() / "Library" / "Application Support" / "Meeting Desk"
    if is_frozen() and is_windows():
        return Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "WhisperScript"
    if is_windows():
        return Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "WhisperScript"
    return repo / ".local"


def _unlock(handle) -> None:
    if is_windows():
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """以非阻塞獨佔鎖保護檔案，並在離開 context 時釋放。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if is_windows():
                import msvcrt
                handle.seek(0)
                if handle.tell() == 0 and path.stat().st_size == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            raise ValueError("這場會議正在另一個視窗處理，請稍後再試。") from exc
        try:
            yield
        finally:
            _unlock(handle)


def _candidate_is_file(path: Path) -> bool:
    return path.is_file()


def whisper_cli_candidates(whisper_root: str | Path) -> list[Path]:
    """列出 whisper.cpp 的既有建置輸出位置。"""
    root = _expand_path(whisper_root)
    candidates = [root / "build" / "bin" / "whisper-cli"]
    if is_windows():
        candidates.extend([
            root / "build" / "bin" / "whisper-cli.exe",
            root / "build" / "bin" / "Release" / "whisper-cli.exe",
        ])
    return candidates


def find_executable(
    name: str,
    *,
    explicit: str | Path | None = None,
    settings: dict | None = None,
    whisper_root: str | Path | None = None,
) -> Path:
    """依設定、PATH、既有預設位置順序尋找可執行檔。"""
    if name not in _EXECUTABLE_ENV:
        raise ValueError(f"不支援的執行檔：{name}")
    env_name = _EXECUTABLE_ENV[name]
    configured = explicit or (settings or {}).get(name.replace("-", "_")) or os.getenv(env_name)
    if configured:
        candidate = _expand_path(configured)
        if _candidate_is_file(candidate):
            return candidate.resolve()
    candidates: list[Path] = []
    if is_frozen() and is_windows():
        install = Path(sys.executable).resolve().parent
        candidates.append(install / ("whisper/build/bin/whisper-cli.exe" if name == "whisper-cli" else f"bin/{name}.exe"))
        if _candidate_is_file(candidates[-1]):
            return candidates[-1].resolve()
    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    if name == "whisper-cli" and whisper_root:
        candidates.extend(whisper_cli_candidates(whisper_root))
    if name == "whisper-cli" and is_frozen() and is_macos():
        candidates.extend(whisper_cli_candidates(Path.home() / "whisper.cpp"))
    for candidate in candidates:
        if _candidate_is_file(candidate):
            return candidate.resolve()
    raise FileNotFoundError(
        f"找不到 {name}。請設定環境變數 {env_name}，或將 {name} 加入 PATH。"
    )


def copy_to_clipboard(text: str) -> None:
    """複製文字；Windows `clip` 以 UTF-16LE 接收輸入。"""
    if is_windows():
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=True, **subprocess_window_flags())
    else:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)


def open_directory(path: Path) -> None:
    """開啟資料夾；Windows 使用系統預設的檔案管理員。"""
    target = Path(path).resolve()
    if is_windows():
        os.startfile(str(target))
    else:
        subprocess.run(["open" if is_macos() else "xdg-open", str(target)], check=True)


def show_in_folder(path: Path) -> None:
    """在檔案管理器中顯示檔案或開啟資料夾。"""
    target = Path(path).expanduser().resolve()
    if is_windows():
        command = ["explorer", f"/select,{target}"] if target.is_file() else ["explorer", str(target)]
        subprocess.run(command, check=False, **subprocess_window_flags())
        return
    elif is_macos():
        command = ["open", "-R", str(target)] if target.is_file() else ["open", str(target)]
    else:
        command = ["xdg-open", str(target)]
    subprocess.run(command, check=True, **subprocess_window_flags())


def show_instance_message(message: str) -> None:
    """讓無主控台的打包程式顯示單一實例提醒。"""
    if is_windows():
        ctypes.windll.user32.MessageBoxW(None, message, "Meeting Desk", 0x40)
    elif is_macos():
        subprocess.run(["osascript", "-e", f'display alert "Meeting Desk" message "{message}"'],
                       check=False, capture_output=True)

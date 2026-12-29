"""本機介面提示的短暫交接；只開啟畫面，不執行設定動作。"""
from __future__ import annotations

import json
import importlib.util
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

import ctypes

from src.platform_support import data_dir, is_frozen, is_macos, is_windows, subprocess_window_flags
from src.cuda_accelerator import detect_nvidia, package_status, recommended_model

REPO = Path(__file__).resolve().parents[2]
SECTIONS = ("gpu", "model", "threads")


def _file(name: str) -> Path:
    return data_dir(REPO) / name


def _mac_app_binary() -> Path | None:
    if sys.platform != "darwin":
        return None
    return next((path / "Contents" / "MacOS" / "Meeting Desk Web"
                 for path in (Path("/Applications/Meeting Desk Web.app"), Path.home() / "Applications" / "Meeting Desk Web.app")
                 if (path / "Contents" / "MacOS" / "Meeting Desk Web").is_file()), None)


def _packaged_mac_data() -> Path:
    return Path.home() / "Library" / "Application Support" / "Meeting Desk"


def _write_private(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.{secrets.token_hex(4)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False)
        os.replace(temporary, path)
        # Windows 的 ACL 由使用者資料目錄控制；chmod 在可用時再縮小權限。
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        temporary.unlink(missing_ok=True)


def _read(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None



def _pid_exists(pid: int) -> bool:
    """確認 session 紀錄的行程是否還在；Windows 不支援 os.kill(..., 0)。"""
    if is_windows():
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False



def try_focus_macos() -> None:
    if sys.platform != "darwin":
        return
    subprocess.run(
        ["osascript", "-e",
         'tell application "System Events" to set frontmost of (first process whose name contains "Meeting Desk" or name contains "Python") to true'],
        check=False, capture_output=True, timeout=2)

def valid_section(section: str) -> str:
    if section not in SECTIONS:
        raise ValueError("section 請選 gpu、model 或 threads。")
    return section


def write_session(port: int, token: str) -> None:
    _write_private(_file("ui-session.json"), {"port": port, "token": token, "pid": os.getpid()})


def clear_session(port: int, token: str) -> None:
    path = _file("ui-session.json")
    value = _read(path)
    if value and value.get("port") == port and value.get("token") == token:
        path.unlink(missing_ok=True)


def read_session() -> dict | None:
    paths = [_file("ui-session.json")]
    if sys.platform == "darwin" and not is_frozen() and not os.getenv("WHISPER_SCRIPT_DATA_DIR"):
        paths.append(_packaged_mac_data() / "ui-session.json")
    for path in paths:
        value = _read(path)
        if not value:
            continue
        port, token, pid = value.get("port"), value.get("token"), value.get("pid")
        if not isinstance(port, int) or not 0 < port < 65536 or not isinstance(token, str) or not token or not isinstance(pid, int) or pid < 1:
            continue
        if not _pid_exists(pid):
            continue
        return value
    return None


def write_pending(section: str) -> None:
    path = _file("ui-reveal.json")
    if _mac_app_binary() and not is_frozen() and not os.getenv("WHISPER_SCRIPT_DATA_DIR"):
        path = _packaged_mac_data() / "ui-reveal.json"
    _write_private(path, {"section": valid_section(section), "time": time.time()})


def take_pending() -> str | None:
    path = _file("ui-reveal.json")
    value = _read(path)
    if not value:
        return None
    path.unlink(missing_ok=True)
    if value.get("section") in SECTIONS and isinstance(value.get("time"), (int, float)) and time.time() - value["time"] < 300:
        return value["section"]
    return None


def send_reveal(session: dict, section: str) -> dict:
    request = Request(f"http://127.0.0.1:{session['port']}/api/ui/reveal",
                      data=json.dumps({"section": valid_section(section)}).encode("utf-8"),
                      headers={"Content-Type": "application/json", "X-Meeting-Desk-Token": session["token"]}, method="POST")
    with urlopen(request, timeout=2) as response:
        return json.load(response)


def launch_app() -> bool:
    installed = Path(os.getenv("LOCALAPPDATA", "")) / "Programs" / "Meeting Desk" / "Meeting Desk Web.exe" if is_windows() and os.getenv("LOCALAPPDATA") else None
    mac_app = _mac_app_binary()
    if installed and installed.is_file():
        command = [str(installed), "--app"]
    elif mac_app:
        command = [str(mac_app), "--app"]
    elif is_frozen():
        executable = Path(sys.executable)
        if is_windows():
            command = [str(executable), "--app"] if executable.is_file() else None
        else:
            command = [str(executable), "--app"] if executable.is_file() else None
    else:
        app = importlib.util.find_spec("webview") is not None
        command = [sys.executable, "-m", "src.web_ui", *(["--app"] if app else [])]
    if not command:
        return False
    subprocess.Popen(command, cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, **subprocess_window_flags())
    return True


def open_settings(section: str = "gpu") -> dict:
    section = valid_section(section)
    if section == "gpu":
        windows = is_windows()
        detected = detect_nvidia()
        status = package_status()
        model = recommended_model(windows=windows, detected=detected)
        if windows:
            if not detected:
                reason = "no_nvidia"
                message = "這台電腦沒有 NVIDIA 顯卡，不需要下載 GPU 加速套件，用 small 就好。"
            elif status == "已安裝":
                reason = "already_installed"
                message = "GPU 加速套件已就緒，可以直接開始轉錄。"
            else:
                reason = None
                message = ""
        elif is_macos():
            reason = "macos_metal"
            message = "Mac 會自動使用 Metal，建議使用 medium 模型，不必下載 GPU 套件。"
        else:
            reason = "linux_cpu"
            message = "這台 Linux 電腦使用 CPU 轉錄，建議使用 medium 模型，不必下載 GPU 套件。"
        if reason:
            return {"ok": True, "opened": False, "focused": False, "skipped": True,
                    "reason": reason, "section": section,
                    "gpu": {"detected": detected, "package_status": status, "downloading": False},
                    "recommended_model": model, "message": message,
                    "next_step": "直接開始轉錄，不用到設定頁。"}
    session = read_session()
    if session:
        try:
            return send_reveal(session, section)
        except (OSError, ValueError):
            pass
    write_pending(section)
    try:
        attempted = launch_app()
    except OSError:
        attempted = False
    deadline = time.monotonic() + 9
    while attempted and time.monotonic() < deadline:
        session = read_session()
        if session:
            try:
                return send_reveal(session, section)
            except (OSError, ValueError):
                pass
        time.sleep(0.2)
    return {"ok": True, "opened": False, "focused": False, "section": section,
            "gpu": {"detected": None, "package_status": "未知", "downloading": False},
            "recommended_model": None,
            "message": "已嘗試開啟 Meeting Desk。請看視窗是否出現；開啟後會自動顯示環境與設定。" if attempted else "找不到可啟動的 Meeting Desk，請先開啟程式。",
            "next_step": "視窗出現後，依畫面標亮的地方操作。"}

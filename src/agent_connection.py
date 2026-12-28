"""Local MCP setup text and connection health; no meeting data is stored."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from src.platform_support import config_dir, is_frozen, subprocess_window_flags

RECENT_SECONDS = 7 * 24 * 60 * 60
LAST_SEEN = "mcp-last-seen.json"


def mark_mcp_seen(repo: Path) -> None:
    path = config_dir(repo) / LAST_SEEN
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".mcp-seen-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"at": datetime.now(timezone.utc).isoformat()}, stream)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def last_seen(repo: Path) -> str | None:
    try:
        value = json.loads((config_dir(repo) / LAST_SEEN).read_text(encoding="utf-8"))["at"]
        seen = datetime.fromisoformat(value)
        if seen.tzinfo and seen <= datetime.now(timezone.utc):
            return value
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def recent_seen(repo: Path) -> bool:
    value = last_seen(repo)
    return bool(value and (datetime.now(timezone.utc) - datetime.fromisoformat(value)).total_seconds() <= RECENT_SECONDS)


def connection_info(repo: Path) -> dict:
    repo = repo.resolve()
    if is_frozen():
        command = str(Path(sys.executable).resolve())
        args = ["--mcp-server"]
        cwd = str(Path(sys.executable).resolve().parent)
        install_command = ""  # The packaged app includes its MCP dependency.
    else:
        venv = repo / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        command = str(venv if venv.is_file() else Path(sys.executable).resolve())
        args = ["-m", "src.mcp_server"]
        cwd = str(repo)
        install_command = (f'"{command}" -m pip install -r "{repo / "requirements-mcp.txt"}"')
    config = {"mcpServers": {"meeting-desk": {"command": command, "args": args, "cwd": cwd}}}
    config_json = json.dumps(config, ensure_ascii=False, indent=2)
    instruction = ("請幫我把以下設定加入你使用的 MCP 客戶端，重新載入連線，"
                   "再呼叫 meeting-desk 的 environment 回報是否成功。請不要修改錄音或逐字稿。\n\n" + config_json)
    paths_ok = Path(command).is_file() and Path(cwd).is_dir()
    check = ([command, "--check-mcp"] if is_frozen() else
             [command, "-c", "import importlib.util,sys; "
              "sys.exit(2) if importlib.util.find_spec('mcp') is None else None; "
              "from src.mcp_server.server import create_server; create_server()"])
    server_ok = False
    dependency_installed = False
    if paths_ok:
        try:
            result = subprocess.run(check, cwd=cwd, capture_output=True, timeout=8,
                                    **subprocess_window_flags())
            server_ok = result.returncode == 0
            dependency_installed = result.returncode != 2
        except (OSError, subprocess.TimeoutExpired):
            pass
    seen = last_seen(repo)
    # A client can use a different Python environment from this local check.
    # A recent MCP call is direct evidence that the client connected.
    connected = recent_seen(repo)
    status = "已接上" if connected else "可以接上" if server_ok else "尚未接上"
    hint = ("最近有 AI 助理連線。" if connected else "本機檢查通過。請把設定貼給 AI 助理。" if server_ok
            else "缺少 MCP 套件。請先複製安裝指令執行。" if paths_ok and not dependency_installed and not is_frozen()
            else "MCP 無法啟動。請重新執行安裝指令。" if paths_ok and not is_frozen()
            else "MCP 尚未就緒，請重新安裝 Meeting Desk。" if is_frozen()
            else "找不到 Python 或安裝目錄，請先檢查安裝。")
    return {"status": status, "hint": hint, "dependency_installed": dependency_installed,
            "server_ok": server_ok, "paths_ok": paths_ok, "last_seen": seen,
            "config_json": config_json, "instruction": instruction,
            "install_command": install_command}

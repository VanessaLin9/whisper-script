"""隔離的一鍵轉錄端到端驗證。涵蓋 HTTP 上傳，無法操作原生選檔對話框或真實拖放。"""
from __future__ import annotations

import argparse
import asyncio
import http.client
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.platform_support import safe_console

SPEECH = "Please review the meeting agenda. We will start the project tomorrow."


class CheckFailed(Exception):
    pass


class TtsFailed(CheckFailed):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def audio_file(args, temp: Path) -> Path:
    if args.audio:
        path = args.audio.resolve()
        require(path.is_file() and path.stat().st_size > 0, "指定音檔不存在或為空。")
        return path
    if sys.platform == "darwin":
        path = temp / "synthetic.aiff"
        command = ["say", "-v", "Alex", "-o", str(path), SPEECH]
    elif os.name == "nt":
        path = temp / "synthetic.wav"
        script = ("Add-Type -AssemblyName System.Speech; "
                  "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "try { $s.SetOutputToWaveFile($env:MEETING_E2E_TTS_PATH); $s.Speak($env:MEETING_E2E_TTS_TEXT) } "
                  "finally { $s.Dispose() }")
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    else:
        raise TtsFailed("此平台沒有內建語音合成；請提供 --audio。")
    try:
        tts_env = os.environ.copy()
        tts_env.update({"MEETING_E2E_TTS_PATH": str(path), "MEETING_E2E_TTS_TEXT": SPEECH})
        result = subprocess.run(command, capture_output=True, timeout=45, check=False, env=tts_env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TtsFailed("語音合成無法啟動；請提供 --audio。") from exc
    if result.returncode != 0 or not path.is_file() or path.stat().st_size == 0:
        raise TtsFailed("語音合成失敗；請提供 --audio 重跑，不能跳過音檔驗證。")
    return path


def executable_paths(args) -> dict[str, str]:
    paths = {}
    if args.bundle_dir:
        bundle = args.bundle_dir.resolve()
        paths = {"whisper_cli": bundle / "whisper/build/bin/whisper-cli.exe",
                 "ffmpeg": bundle / "bin/ffmpeg.exe", "ffprobe": bundle / "bin/ffprobe.exe"}
    for key, value in (("whisper_cli", args.whisper_cli), ("ffmpeg", args.ffmpeg),
                       ("ffprobe", args.ffprobe)):
        if value:
            paths[key] = value.resolve()
    for name, path in paths.items():
        require(path.is_file(), f"找不到 {name} 執行檔。")
    return {key: str(path) for key, path in paths.items()}


def isolated_settings(args, temp: Path) -> tuple[dict[str, str], Path, Path]:
    config, data, meetings = (temp / name for name in ("config", "data", "meetings"))
    for folder in (config, data, meetings):
        folder.mkdir()
    root = args.whisper_root.resolve() if args.whisper_root else temp / "whisper"
    if args.model_file:
        require(not args.whisper_root, "--model-file 複製模型時不可同時指定 --whisper-root。")
        source = args.model_file.resolve()
        require(source.is_file() and source.stat().st_size > 0, "模型檔不存在或為空。")
        destination = root / "models" / f"ggml-{args.model}.bin"
        destination.parent.mkdir(parents=True)
        shutil.copyfile(source, destination)
    require((root / "models" / f"ggml-{args.model}.bin").is_file(), "找不到指定模型。")
    paths = executable_paths(args)
    settings = {"output_root": str(meetings), "whisper_root": str(root),
                "model": args.model, "language": "en", "accelerator": "cpu", **paths}
    (config / "desktop_settings.json").write_text(json.dumps(settings), encoding="utf-8")
    env = os.environ.copy()
    env.update({"WHISPER_SCRIPT_CONFIG_DIR": str(config), "WHISPER_SCRIPT_DATA_DIR": str(data),
                "MEETING_RECORDS_DIR": str(meetings), "MEETING_DESK_FORCE_WIZARD": "1",
                "WHISPER_ROOT": str(root), "BROWSER": "true"})
    env.update({"WHISPER_CLI": paths["whisper_cli"]} if "whisper_cli" in paths else {})
    env.update({"FFMPEG": paths["ffmpeg"]} if "ffmpeg" in paths else {})
    env.update({"FFPROBE": paths["ffprobe"]} if "ffprobe" in paths else {})
    return env, data, meetings


def request(port: int, token: str | None, method: str, route: str,
            body: bytes | None = None, headers: dict | None = None) -> tuple[int, dict]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    fields = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if token is not None:
        fields["X-Meeting-Desk-Token"] = token
    try:
        connection.request(method, route, body=body, headers=fields)
        response = connection.getresponse()
        payload = response.read()
        return response.status, json.loads(payload)
    finally:
        connection.close()


def check_outputs(result: dict, meetings: Path) -> Path:
    require(result.get("ok") is True, "轉錄結果未成功。")
    require(bool(result.get("backend")), "結果缺少 backend。")
    files = result.get("files") or {}
    for name in ("raw", "srt"):
        path = Path(files.get(name) or "")
        require(path.is_file() and path.stat().st_size > 0 and path.read_text(encoding="utf-8-sig").strip(),
                f"{name} 輸出不存在、為空或只有空白。")
        require(path.resolve().is_relative_to(meetings.resolve()), f"{name} 輸出不在隔離目錄。")
    folder = Path(result.get("meeting", {}).get("id") or "")
    require(folder.is_dir() and folder.resolve().is_relative_to(meetings.resolve()), "會議資料夾不存在。")
    return Path(files["raw"])


def check_log(raw: Path, log_paths: list[Path]) -> None:
    transcript = raw.read_text(encoding="utf-8-sig")
    words = {word.casefold() for word in re.findall(r"[A-Za-z]{5,}", transcript)}
    words -= {"meeting", "whisper", "desktop", "model", "audio", "transcript", "process"}
    phrases = set(re.findall(r"[\u3400-\u9fff]{2,}", transcript)) - {"會議", "轉錄", "完成"}
    logs = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in log_paths if path.is_file()).casefold()
    require(bool(words or phrases), "逐字稿沒有可用於 log 檢查的詞。")
    require(not any(re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", logs) for word in words)
            and not any(phrase in logs for phrase in phrases),
            "診斷 log 含逐字稿詞彙。")


def web(args, audio: Path, env: dict, data: Path, meetings: Path, temp: Path) -> None:
    command = [str(args.exe.resolve())] if args.exe else [sys.executable, "-m", "src.web_ui"]
    log_path = temp / "web-output.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 35
            while True:
                require(process.poll() is None, "Web 伺服器提前結束；請檢查隔離環境與執行檔。")
                session_path = data / "ui-session.json"
                if session_path.is_file():
                    try:
                        session = json.loads(session_path.read_text(encoding="utf-8"))
                        port, token = session["port"], session["token"]
                        if session.get("pid") == process.pid and isinstance(port, int) and token:
                            status, _ = request(port, token, "GET", "/api/process/nonexistent")
                            if status == 404:
                                break
                    except (OSError, ValueError, KeyError, ConnectionError):
                        pass
                require(time.monotonic() < deadline, "Web 伺服器啟動逾時；請檢查 session 檔與 loopback 連線。")
                time.sleep(0.25)
            payload = audio.read_bytes()
            filename = quote(audio.name, safe="")
            upload_headers = {"Content-Type": "application/octet-stream",
                              "X-Meeting-Desk-Filename": filename,
                              "X-Meeting-Desk-Modified": str(int(audio.stat().st_mtime * 1000))}
            status, _ = request(port, None, "POST", "/api/audio/upload", payload, upload_headers)
            require(status == 401, "缺 token 的請求未回傳 401。")
            status, _ = request(port, token, "POST", "/api/audio/upload", b"x",
                                {**upload_headers, "X-Meeting-Desk-Filename": "invalid.txt"})
            require(status == 400, "不支援副檔名的請求未回傳 400。")
            status, uploaded = request(port, token, "POST", "/api/audio/upload", payload, upload_headers)
            require(status == 200 and uploaded.get("ok"), "音檔上傳失敗。")
            uploaded_path = Path(uploaded["path"])
            require(uploaded_path.is_file(), "上傳暫存檔不存在。")
            try:
                body = json.dumps({"path": str(uploaded_path)}).encode("utf-8")
                status, started = request(port, token, "POST", "/api/audio/start", body,
                                          {"Content-Type": "application/json"})
                require(status == 202 and started.get("ok") and started.get("id"), "一鍵轉錄啟動失敗。")
                require(not uploaded_path.exists(), "啟動後上傳暫存檔未刪除。")
                deadline = time.monotonic() + args.timeout
                while True:
                    status, state = request(port, token, "GET", "/api/process/" + started["id"])
                    require(status == 200 and state.get("ok"), "無法查詢 Web 進度。")
                    if state.get("done"):
                        raw = check_outputs(state.get("result") or {}, meetings)
                        break
                    require(time.monotonic() < deadline, "Web 轉錄逾時。")
                    time.sleep(0.8)
                check_log(raw, [log_path, *list((data / "logs").glob("*.log"))])
                print("Web：上傳、轉錄、輸出、負面案例及 log 檢查通過。")
            finally:
                uploaded_path.unlink(missing_ok=True)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=8)


async def mcp(args, audio: Path, env: dict, meetings: Path, temp: Path) -> None:
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as exc:
        raise CheckFailed("缺少 mcp SDK；請先安裝 requirements-mcp.txt。") from exc
    python = str(args.mcp_python.resolve()) if args.mcp_python else sys.executable
    stderr_path = temp / "mcp-output.log"
    with stderr_path.open("w", encoding="utf-8") as stderr:
        parameters = StdioServerParameters(command=python, args=["-m", "src.mcp_server"],
                                           env=env, cwd=str(ROOT))
        async with stdio_client(parameters, errlog=stderr) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=30)
                async def call(name, arguments):
                    reply = await asyncio.wait_for(session.call_tool(name, arguments), timeout=35)
                    require(not reply.is_error and isinstance(reply.structured_content, dict),
                            f"MCP {name} 失敗。")
                    return reply.structured_content
                environment = await call("environment", {})
                require(bool(environment.get("settings")), "MCP environment 缺少設定。")
                started = await call("transcribe_start", {"path": str(audio)})
                require(bool(started.get("job_id")), "MCP 未建立轉錄工作。")
                deadline = time.monotonic() + args.timeout
                while True:
                    require(time.monotonic() < deadline, "MCP 轉錄逾時。")
                    state = await call("transcribe_status", {"job_id": started["job_id"], "wait_seconds": 5})
                    if state.get("status") == "completed":
                        raw = check_outputs({"ok": True, **state}, meetings)
                        check_log(raw, [stderr_path])
                        print("MCP：原始碼 stdio server 的轉錄、輸出及 log 檢查通過。")
                        return
                    require(state.get("status") == "running", f"MCP 轉錄未完成（狀態：{state.get('status')}）。")


def main() -> int:
    safe_console()
    parser = argparse.ArgumentParser(description="Meeting Desk 一鍵轉錄端到端驗證")
    parser.add_argument("--mode", choices=("web", "mcp", "both"), default="both")
    parser.add_argument("--audio", type=Path)
    parser.add_argument("--model", default="base")
    parser.add_argument("--model-file", type=Path)
    parser.add_argument("--whisper-root", type=Path)
    parser.add_argument("--whisper-cli", type=Path)
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--ffprobe", type=Path)
    parser.add_argument("--bundle-dir", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--mcp-python", type=Path)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--allow-skip-mcp", action="store_true")
    args = parser.parse_args()
    try:
        require(args.timeout > 0, "--timeout 必須大於 0。")
        require(args.mode != "mcp" or not args.exe, "--exe 僅適用 Web；MCP 使用原始碼。")
        if args.mode in ("mcp", "both"):
            if importlib.util.find_spec("mcp") is None:
                if not (args.mode == "both" and args.allow_skip_mcp):
                    raise CheckFailed("缺少 mcp SDK；請先安裝 requirements-mcp.txt。")
                print("MCP：已明確跳過（缺少 mcp SDK）。")
                args.mode = "web"
        with tempfile.TemporaryDirectory(prefix="meeting-desk-e2e-") as folder:
            temp = Path(folder)
            env, data, meetings = isolated_settings(args, temp)
            audio = audio_file(args, temp)
            print("限制：此腳本驗證 HTTP 上傳，無法自動操作原生選檔對話框或真實拖放。")
            if args.mode in ("web", "both"):
                web(args, audio, env, data, meetings, temp)
            if args.mode in ("mcp", "both"):
                if args.exe:
                    print("MCP：使用 repo 原始碼與隔離設定；安裝版 exe 不提供 MCP server。")
                mcp_audio = audio
                if args.mode == "both":
                    mcp_audio = temp / ("mcp_synthetic" + audio.suffix)
                    shutil.copyfile(audio, mcp_audio)
                asyncio.run(mcp(args, mcp_audio, env, meetings, temp))
        print("端到端驗證通過，隔離資料已清除。")
        return 0
    except Exception as exc:
        def known_failure(error):
            if isinstance(error, CheckFailed):
                return str(error)
            if isinstance(error, BaseExceptionGroup):
                return next((message for item in error.exceptions if (message := known_failure(item))), None)
            return None
        print(f"端到端驗證失敗：{known_failure(exc) or '執行或連線發生錯誤。'}", file=sys.stderr)
        return 3 if isinstance(exc, TtsFailed) else 1


if __name__ == "__main__":
    sys.exit(main())

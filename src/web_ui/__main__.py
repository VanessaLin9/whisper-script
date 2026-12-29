"""啟動本機 Meeting Desk 網頁與選用的獨立視窗。"""
import argparse
import json
import logging
import sys
import threading
import webbrowser
import http.client
from contextlib import ExitStack
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.common.error_log import exception_log_summary
from src.platform_support import data_dir, file_lock, find_executable, is_frozen, is_windows, safe_console, show_instance_message
from .ui_control import read_session, send_reveal, take_pending, try_focus_macos, write_pending
from .server import WebServer
from .windows_webview import bind_windows_webview_lifecycle


def _configure_packaged_log(folder: Path) -> None:
    log_dir = folder / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "meeting-desk.log", maxBytes=512_000,
                                  backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger("meeting_desk.launch").addHandler(handler)


def _show_instance_busy() -> None:
    message = "Meeting Desk 已經開著了"
    if is_frozen():
        show_instance_message(message)
    else:
        print(message, file=sys.stderr)


def _serve_app(server, webview) -> None:
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        window = webview.create_window("Meeting Desk", server.url, width=1240, height=800,
                                       min_size=(900, 600))
        if window is not None and hasattr(window, "events"):
            close_requested = False
            confirmation_open = False
            def closing():
                nonlocal confirmation_open
                if not close_requested and server.has_active_process():
                    if not confirmation_open:
                        confirmation_open = True
                        def confirm_close():
                            nonlocal confirmation_open
                            try:
                                window.run_js("window.meetingDeskConfirmClose()")
                            except Exception:
                                confirmation_open = False
                                logging.getLogger("meeting_desk.launch").exception("無法顯示關閉確認框")
                        threading.Thread(target=confirm_close, daemon=True).start()
                    return False
                return True
            window.events.closing += closing
            bind_windows_webview_lifecycle(window)
            def request_close():
                nonlocal close_requested
                close_requested = True
                server.cancel_processes()
            def cancel_close():
                nonlocal confirmation_open
                confirmation_open = False
            def focus():
                window.show()
                try:
                    window.restore()
                except Exception:
                    pass
                if is_windows():
                    try:
                        import ctypes
                        handle = getattr(window, "_hwnd", None)
                        if handle:
                            ctypes.windll.user32.SetForegroundWindow(handle)
                    except Exception:
                        pass
                else:
                    try:
                        try_focus_macos()
                    except Exception:
                        pass
            def reveal(section):
                window.run_js(f"window.meetingDeskRevealSettings({json.dumps(section)})")
            def choose_audio():
                from src.desktop.service import AUDIO_EXTENSIONS
                types = ("Audio and video (" + ";".join("*" + suffix for suffix in sorted(AUDIO_EXTENSIONS)) + ")",)
                selected = window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=types)
                return selected[0] if selected else ""
            server.window_controls = {"close": request_close, "cancel_close": cancel_close,
                                      "destroy": window.destroy, "focus": focus, "reveal": reveal,
                                      "choose_audio": choose_audio}
        webview.start()
    except Exception:
        if not is_windows():
            raise
        message = "無法建立獨立視窗，已改用預設瀏覽器開啟 Meeting Desk。"
        if is_frozen():
            show_instance_message(message)
        else:
            print(message, file=sys.stderr)
        webbrowser.open(server.url)
        worker.join()
    finally:
        if hasattr(server, "cancel_processes"):
            server.cancel_processes()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def main(argv=None):
    safe_console()
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--check-mcp"]:
        import importlib.util
        if importlib.util.find_spec("mcp") is None:
            return 2
        from src.mcp_server.server import create_server
        create_server()
        return 0
    if argv == ["--mcp-server"]:
        from src.mcp_server.server import main as mcp_main
        return mcp_main()
    if len(argv) == 2 and argv[0] == "--mcp-transcribe-worker":
        from src.mcp_server.transcription_worker import main as worker_main
        return worker_main([argv[1]])
    if argv in (["--self-test"], ["--self-test", "--expect-first-run"]):
        return _self_test(expect_first_run=argv == ["--self-test", "--expect-first-run"])
    parser = argparse.ArgumentParser(description="啟動 Meeting Desk 本機介面")
    parser.add_argument("--app", action="store_true", help="以獨立視窗開啟（需要 pywebview）")
    args = parser.parse_args(argv)

    webview = None
    if args.app:
        try:
            import webview
        except ImportError:
            print("無法啟動獨立視窗：尚未安裝 pywebview。請執行 python3 -m pip install -r requirements-webview.txt，或改用 python3 -m src.web_ui 開啟瀏覽器模式。", file=sys.stderr)
            return 2

    folder = data_dir(Path(__file__).resolve().parents[2])
    lock_stack = ExitStack()
    try:
        if args.app:
            try:
                lock_stack.enter_context(file_lock(folder / "meeting-desk.instance.lock"))
            except ValueError:
                pending = take_pending()
                if pending:
                    try:
                        send_reveal(read_session(), pending)
                    except (OSError, ValueError, TypeError):
                        write_pending(pending)
                    return 0
                _show_instance_busy()
                return 1
        with lock_stack:
            if is_frozen():
                _configure_packaged_log(folder)
            try:
                server = WebServer()
            except OSError:
                server = WebServer(0)
            if not is_frozen():
                print(f"Meeting Desk 本機介面：{server.url}", flush=True)
            if args.app:
                _serve_app(server, webview)
            else:
                webbrowser.open(server.url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    if hasattr(server, "cancel_processes"):
                        server.cancel_processes()
                    server.server_close()
    except Exception as exc:
        if is_frozen():
            logging.getLogger("meeting_desk.launch").error("啟動失敗：%s", exception_log_summary(exc))
        raise
    return 0


def _self_test(*, expect_first_run: bool = False) -> int:
    """CI 專用：以真正的 HTTP handler 驗證本機邊界，不讀使用者資料。"""
    if is_frozen() and is_windows():
        install = Path(sys.executable).resolve().parent
        for name, relative in (("whisper-cli", "whisper/build/bin/whisper-cli.exe"),
                               ("ffmpeg", "bin/ffmpeg.exe")):
            expected = (install / relative).resolve()
            try:
                if find_executable(name) != expected or not expected.is_file():
                    return 1
            except FileNotFoundError:
                return 1
    server = WebServer(0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        def request(path, host, token=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            headers = {"Host": host}
            if token:
                headers["X-Meeting-Desk-Token"] = token
            try:
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()
        host = f"127.0.0.1:{server.server_port}"
        boundaries_ok = (request("/", host)[0] == 200 and
                         request("/favicon.ico", host)[0] == 200 and
                         request("/api/model/status", host)[0] == 401 and
                         request("/", "invalid.example")[0] == 403)
        if not boundaries_ok:
            return 1
        if is_frozen() or expect_first_run:
            status, body = request("/api/setup", host, server.token)
            if status != 200:
                return 1
            setup = json.loads(body)
            if not setup.get("frozen") or (expect_first_run and not setup.get("wizard")):
                return 1
        return 0
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())

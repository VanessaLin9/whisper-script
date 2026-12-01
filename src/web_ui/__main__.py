"""啟動本機 Meeting Desk 網頁與選用的獨立視窗。"""
import argparse
import logging
import sys
import threading
import webbrowser
from contextlib import ExitStack
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.platform_support import data_dir, file_lock, is_frozen, is_windows, show_instance_message
from .server import WebServer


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
            class CloseBridge:
                def close(self):
                    nonlocal close_requested
                    close_requested = True
                    server.cancel_processes()
                    window.destroy()
                def cancel_close(self):
                    nonlocal confirmation_open
                    confirmation_open = False
            bridge = CloseBridge()
            window.expose(bridge.close, bridge.cancel_close)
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
            logging.getLogger("meeting_desk.launch").error("啟動失敗：%s", type(exc).__name__)
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

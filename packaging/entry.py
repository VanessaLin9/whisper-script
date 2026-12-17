"""PyInstaller 的獨立視窗入口。"""
import sys
from src.web_ui.__main__ import main
from src.platform_support import safe_console

if __name__ == "__main__":
    safe_console()
    args = sys.argv[1:]
    known = args in (["--self-test"], ["--self-test", "--expect-first-run"], ["--mcp-server"], ["--check-mcp"])
    worker = len(args) == 2 and args[0] == "--mcp-transcribe-worker"
    raise SystemExit(main(args if known or worker else ["--app"]))

"""PyInstaller 的獨立視窗入口。"""
import sys
from src.web_ui.__main__ import main
from src.platform_support import safe_console

if __name__ == "__main__":
    safe_console()
    args = sys.argv[1:]
    raise SystemExit(main(args if args in (["--self-test"], ["--self-test", "--expect-first-run"],
                                         ["--mcp-server"], ["--check-mcp"]) else ["--app"]))

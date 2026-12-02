"""PyInstaller 的獨立視窗入口。"""
import sys
from src.web_ui.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(["--self-test"] if sys.argv[1:] == ["--self-test"] else ["--app"]))

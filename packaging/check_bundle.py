"""列出打包檔案，並拒絕使用者資料或模型。"""
import argparse
from pathlib import Path

FORBIDDEN_PARTS = {'.local', '.git', '.venv', 'tests', 'MeetingRecords',
                   'prompt_notes', 'desktop_settings.json', 'prompt_sources.json'}


def forbidden(path: Path) -> bool:
    return any(part in FORBIDDEN_PARTS or part == '.env' or part.startswith('.env.')
               or (part.startswith('ggml-') and part.endswith('.bin'))
               for part in path.parts)


def check_bundle(root: Path) -> list[Path]:
    files = sorted(p.relative_to(root) for p in root.rglob('*') if p.is_file())
    for path in files:
        print(path)
    return [p for p in files if forbidden(p)]


def main() -> int:
    parser = argparse.ArgumentParser(description='檢查打包內容')
    parser.add_argument('bundle', type=Path)
    root = parser.parse_args().bundle
    if not root.is_dir():
        parser.error('找不到打包資料夾。')
    bad = check_bundle(root)
    if bad:
        print('打包內容含有禁止的檔案。')
        return 1
    print('打包內容檢查通過。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

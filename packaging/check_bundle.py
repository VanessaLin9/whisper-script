"""檢查公開產物的相對檔案名稱；不讀取內容。"""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
from _console import safe_console

PRIVATE_DIRS = {'.local', '.git', '.venv', 'meetingrecords', 'prompt_notes', 'tests'}
PRIVATE_FILES = {'desktop_settings.json', 'prompt_sources.json'}


def forbidden(path: Path | str) -> bool:
    parts = PurePosixPath(str(path).replace('\\', '/')).parts
    lower = [part.casefold() for part in parts]
    if any(part in PRIVATE_DIRS for part in lower):
        return True
    name = lower[-1] if lower else ''
    if name in PRIVATE_FILES or name == '.env' or name.startswith('.env.'):
        return True
    if name.startswith('ggml-') and name.endswith('.bin'):
        return True
    # 提示詞筆記可能被放錯目錄；第三方 README.md 與 metadata.md 可留在 bundle。
    stem = name[:-3] if name.endswith('.md') else ''
    return bool(stem and (stem in {'prompt', 'prompts', 'prompt_note'} or
                          stem.startswith(('prompt-', 'prompt_')) or
                          stem.endswith(('_prompt', '-prompt'))))


def file_names(source: Path) -> list[str]:
    if source.is_dir():
        return sorted(p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file())
    if source.suffix.casefold() == '.zip':
        with ZipFile(source) as archive:
            return sorted(name for name in archive.namelist() if not name.endswith('/'))
    if source.is_file():
        return [line.strip() for line in source.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
    raise FileNotFoundError(source)


def check_bundle(source: Path) -> list[Path]:
    names = file_names(source)
    for name in names:
        print(name)
    return [Path(name) for name in names if forbidden(name)]


def main() -> int:
    safe_console()
    parser = argparse.ArgumentParser(description='檢查資料夾、zip 或逐行檔案清單')
    parser.add_argument('source', type=Path)
    parser.add_argument('--list-out', type=Path)
    args = parser.parse_args()
    names = file_names(args.source)
    if args.list_out:
        args.list_out.write_text('\n'.join(names) + '\n', encoding='utf-8', newline='\n')
    bad = check_bundle(args.source)
    if bad:
        print('打包內容含有禁止的檔案：' + ', '.join(map(str, bad)))
        return 1
    print('打包內容檢查通過。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

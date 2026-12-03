"""下載固定版 Windows 建置相依；下載後核對大小與 SHA-256。"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from _console import safe_console

NAMES = {'whisper_cli', 'ffmpeg', 'webview2', 'ci_tiny_model', 'ci_speech_sample', 'inno_setup', 'traditional_chinese_isl'}


def validate(specs: dict, *, allow_file: bool = False) -> None:
    if set(specs) != NAMES:
        raise ValueError('Windows 相依項目不完整')
    for name, spec in specs.items():
        url = spec['url']
        parsed = urlsplit(url)
        if parsed.scheme != 'https' and not (allow_file and parsed.scheme == 'file'):
            raise ValueError(f'{name}: 必須使用 HTTPS 固定網址')
        if parsed.query or parsed.fragment or re.search(r'(^|[/._-])latest([/._-]|$)', url, re.I):
            raise ValueError(f'{name}: 禁止 latest 或動態網址')
        if not re.fullmatch(r'[0-9a-f]{64}', spec['sha256']):
            raise ValueError(f'{name}: SHA-256 格式錯誤')
        if 'size' in spec and (type(spec['size']) is not int or spec['size'] <= 0):
            raise ValueError(f'{name}: 大小錯誤')
        filename = spec['filename']
        if not filename or filename in {'.', '..'} or '/' in filename or '\\' in filename:
            raise ValueError(f'{name}: 檔名錯誤')


def fetch(spec: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / spec['filename']
    temp = target.with_name(target.name + '.partial')
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(spec['url'], timeout=60) as response, temp.open('wb') as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        if digest.hexdigest() != spec['sha256'] or ('size' in spec and size != spec['size']):
            raise ValueError('下載檔的大小或 SHA-256 不符')
        temp.replace(target)
        return target
    finally:
        temp.unlink(missing_ok=True)


def main() -> None:
    safe_console()
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, default=Path('packaging/dependencies.json'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--only', choices=sorted(NAMES), nargs='*')
    args = parser.parse_args()
    specs = json.loads(args.manifest.read_text(encoding='utf-8'))['windows_build']
    validate(specs)
    for name in args.only or sorted(NAMES):
        path = fetch(specs[name], args.output)
        print(f'{name}: {path}')


if __name__ == '__main__':
    main()

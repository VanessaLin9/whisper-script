"""準備 onedir 產物、安裝清單與 Release 內容。"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from _console import safe_console


def version(ref: str, sha: str) -> tuple[str, str]:
    if ref.startswith('refs/tags/v'):
        value = ref.removeprefix('refs/tags/v')
        if not re.fullmatch(r'\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.-]+)?', value):
            raise ValueError('tag 版本不合法')
        numeric = '.'.join(re.match(r'(\d+)\.(\d+)\.(\d+)', value).groups())
        return value, numeric
    if not re.fullmatch(r'[0-9a-f]{7,40}', sha):
        raise ValueError('commit SHA 不合法')
    return '0.0.0-dev-' + sha[:7], '0.0.0'


def copy_inputs(bundle: Path, deps: Path) -> None:
    with zipfile.ZipFile(deps / 'whisper-bin-x64.zip') as archive:
        wanted = [name for name in archive.namelist() if name.startswith('Release/') and
                  (name == 'Release/whisper-cli.exe' or (name.lower().endswith('.dll') and not name.endswith('SDL2.dll')))]
        if ('Release/whisper-cli.exe' not in wanted or
                not any(Path(name).name.lower().startswith('ggml-cpu') and name.lower().endswith('.dll') for name in wanted)):
            raise ValueError('whisper-cli zip 內容異常')
        target = bundle / 'whisper/build/bin'
        target.mkdir(parents=True, exist_ok=True)
        for name in wanted:
            (target / Path(name).name).write_bytes(archive.read(name))
    with zipfile.ZipFile(deps / 'ffmpeg-win64.zip') as archive:
        names = archive.namelist()
        for basename, relative in [('ffmpeg.exe','bin/ffmpeg.exe'), ('ffprobe.exe','bin/ffprobe.exe'), ('LICENSE.txt','FFmpeg-LICENSE.txt')]:
            matches = [name for name in names if name.endswith('/' + ('bin/' if basename.endswith('.exe') else '') + basename)]
            if len(matches) != 1:
                raise ValueError('ffmpeg zip 內容異常：' + basename)
            target = bundle / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(matches[0]))
    shutil.copy2(deps / 'MicrosoftEdgeWebview2Setup.exe', bundle / 'MicrosoftEdgeWebview2Setup.exe')
    shutil.copy2('packaging/THIRD_PARTY_LICENSES.txt', bundle / 'THIRD_PARTY_LICENSES.txt')
    shutil.copy2('desktop/assets/MeetingDesk.ico', bundle / 'MeetingDesk.ico')


def make_zip(bundle: Path, output: Path) -> None:
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(bundle.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(bundle).as_posix())


def file_list(bundle: Path, output: Path) -> None:
    output.write_text('\n'.join(p.relative_to(bundle).as_posix() for p in sorted(bundle.rglob('*')) if p.is_file()) + '\n', encoding='utf-8', newline="\n")


def sums(paths: list[Path], output: Path) -> None:
    output.write_text(''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in paths), encoding='utf-8', newline="\n")


def release_notes(template: Path, sums_path: Path, version_value: str, output: Path) -> None:
    if not re.fullmatch(r'[0-9A-Za-z.-]+', version_value):
        raise ValueError('版本字串不合法')
    text = template.read_text(encoding='utf-8').replace('{version}', version_value).replace('{sha256sums}', sums_path.read_text(encoding='utf-8'))
    output.write_text(text, encoding='utf-8', newline="\n")


def main() -> None:
    safe_console()
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['version', 'assemble', 'zip', 'list', 'sums', 'notes'])
    parser.add_argument('args', nargs='*')
    a = parser.parse_args()
    if a.action == 'version':
        print(*version(*a.args), sep='\n')
    elif a.action == 'assemble':
        copy_inputs(*map(Path, a.args))
    elif a.action == 'zip':
        make_zip(*map(Path, a.args))
    elif a.action == 'list':
        file_list(*map(Path, a.args))
    elif a.action == 'sums':
        sums([Path(x) for x in a.args[:-1]], Path(a.args[-1]))
    else:
        release_notes(Path(a.args[0]), Path(a.args[1]), a.args[2], Path(a.args[3]))


if __name__ == '__main__':
    main()

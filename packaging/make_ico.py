"""用系統 sips 與標準庫從來源 PNG 產生多尺寸圖示。"""
import struct
import subprocess
import tempfile
from pathlib import Path
from _console import safe_console

ROOT = Path(__file__).resolve().parents[1]
source = ROOT / 'desktop' / 'assets' / 'MeetingDesk.png'
target = ROOT / 'desktop' / 'assets' / 'MeetingDesk.ico'


def main():
    safe_console()
    sizes = (16, 24, 32, 48, 64, 128, 256)
    with tempfile.TemporaryDirectory() as tmp:
        images = []
        for size in sizes:
            image = Path(tmp) / f'{size}.png'
            subprocess.run(['sips', '-z', str(size), str(size), str(source), '--out', str(image)],
                           check=True, stdout=subprocess.DEVNULL)
            images.append(image.read_bytes())
    offset = 6 + 16 * len(sizes)
    entries = []
    for size, payload in zip(sizes, images):
        entries.append(struct.pack('<BBBBHHII', size if size < 256 else 0,
                                   size if size < 256 else 0, 0, 0, 1, 32,
                                   len(payload), offset))
        offset += len(payload)
    target.write_bytes(struct.pack('<HHH', 0, 1, len(sizes)) + b''.join(entries) + b''.join(images))
    print(target)


if __name__ == '__main__':
    main()

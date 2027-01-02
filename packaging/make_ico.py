"""用系統 sips 與標準庫從來源 PNG 產生多尺寸圖示。"""
import struct
import subprocess
import tempfile
from pathlib import Path
from _console import safe_console

ROOT = Path(__file__).resolve().parents[1]
source = ROOT / 'desktop' / 'assets' / 'MeetingDesk.png'
small_source = ROOT / 'desktop' / 'assets' / 'MeetingDesk-small.png'
# 網頁圖示和 Windows 圖示是同一份，一起產生才不會不同步。
targets = (ROOT / 'desktop' / 'assets' / 'MeetingDesk.ico',
           ROOT / 'src' / 'web_ui' / 'static' / 'favicon.ico')


def main():
    safe_console()
    sizes = (16, 24, 32, 48, 64, 128, 256)
    with tempfile.TemporaryDirectory() as tmp:
        images = []
        for size in sizes:
            image = Path(tmp) / f'{size}.png'
            # 32 px 以下聲波會糊成一團，改用只有水杯的小尺寸原稿。
            origin = small_source if size <= 32 else source
            subprocess.run(['sips', '-z', str(size), str(size), str(origin), '--out', str(image)],
                           check=True, stdout=subprocess.DEVNULL)
            images.append(image.read_bytes())
    offset = 6 + 16 * len(sizes)
    entries = []
    for size, payload in zip(sizes, images):
        entries.append(struct.pack('<BBBBHHII', size if size < 256 else 0,
                                   size if size < 256 else 0, 0, 0, 1, 32,
                                   len(payload), offset))
        offset += len(payload)
    content = struct.pack('<HHH', 0, 1, len(sizes)) + b''.join(entries) + b''.join(images)
    for target in targets:
        target.write_bytes(content)
        print(target)


if __name__ == '__main__':
    main()

"""在 iconutil 無法轉換時，將 sips 產生的 PNG 封裝為 icns。"""
import argparse
import struct
from pathlib import Path
from _console import safe_console

SIZES = ((16, b'icp4'), (32, b'icp5'), (64, b'icp6'),
         (128, b'ic07'), (256, b'ic08'), (512, b'ic09'), (1024, b'ic10'))


def main():
    safe_console()
    parser = argparse.ArgumentParser()
    parser.add_argument('iconset', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    chunks = []
    for size, code in SIZES:
        if size == 64:
            name = 'icon_32x32@2x.png'
        elif size == 1024:
            name = 'icon_512x512@2x.png'
        else:
            name = f'icon_{size}x{size}.png'
        payload = (args.iconset / name).read_bytes()
        chunks.append(code + struct.pack('>I', len(payload) + 8) + payload)
    content = b''.join(chunks)
    args.output.write_bytes(b'icns' + struct.pack('>I', len(content) + 8) + content)


if __name__ == '__main__':
    main()

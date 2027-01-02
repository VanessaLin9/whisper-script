#!/usr/bin/env bash
# 產生 macOS .iconset：make-iconset.sh <輸出資料夾>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ICONSET="$1"
mkdir -p "$ICONSET"
render() {
  local pixels="$1" name="$2" source="$ROOT/desktop/assets/MeetingDesk.png"
  # 32 px 以下聲波會糊成一團，改用只有水杯的小尺寸原稿。
  if [ "$pixels" -le 32 ]; then source="$ROOT/desktop/assets/MeetingDesk-small.png"; fi
  sips -z "$pixels" "$pixels" "$source" --out "$ICONSET/$name" >/dev/null
}
for size in 16 32 128 256 512; do
  render "$size" "icon_${size}x${size}.png"
  render "$((size * 2))" "icon_${size}x${size}@2x.png"
done

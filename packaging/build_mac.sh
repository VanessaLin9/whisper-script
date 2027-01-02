#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
OUT="$ROOT/.local/pkg-build"
export PYINSTALLER_CONFIG_DIR="$OUT/cache"
ICONSET="$OUT/MeetingDesk.iconset"
bash "$ROOT/scripts/make-iconset.sh" "$ICONSET"
if ! iconutil -c icns "$ICONSET" -o "$OUT/MeetingDesk.icns"; then
  python3 "$ROOT/packaging/make_icns.py" "$ICONSET" "$OUT/MeetingDesk.icns"
fi
"$ROOT/.local/build-venv/bin/python" -m pip install -r requirements-mcp.txt
"$ROOT/.local/build-venv/bin/python" -m PyInstaller --noconfirm --clean \
  --workpath "$OUT/build" --distpath "$OUT/dist" \
  "$ROOT/packaging/meeting_desk.spec"
"$ROOT/.local/build-venv/bin/python" "$ROOT/packaging/check_bundle.py" "$OUT/dist/Meeting Desk Web.app"
codesign --force --deep --sign - "$OUT/dist/Meeting Desk Web.app"
codesign --verify --deep --verbose=2 "$OUT/dist/Meeting Desk Web.app"
printf '完成：%s\n' "$OUT/dist/Meeting Desk Web.app"

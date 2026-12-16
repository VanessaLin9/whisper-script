# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
app_name = 'Meeting Desk Web'
icon = (root / '.local' / 'pkg-build' / 'MeetingDesk.icns' if sys.platform == 'darwin'
        else root / 'desktop' / 'assets' / 'MeetingDesk.ico')
modules = (collect_submodules('src') + collect_submodules('scripts')
           + collect_submodules('mcp', filter=lambda name: name != 'mcp.cli' and not name.startswith('mcp.cli.'))
           + collect_submodules('mcp_types'))
a = Analysis(
    [str(root / 'packaging' / 'entry.py')],
    pathex=[str(root)],
    binaries=[],
    datas=[(str(root / 'src' / 'web_ui' / 'static'), 'src/web_ui/static'),
           (str(root / 'src' / 'notes_formats'), 'src/notes_formats'),
           (str(root / 'src' / 'builtin_proofread.md'), 'src'),
           (str(root / 'packaging' / 'dependencies.json'), 'packaging'),
           (str(root / 'docs' / 'meeting-summary-spec.md'), 'docs')],
    hiddenimports=modules,
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=app_name,
          debug=False, bootloader_ignore_signals=False, strip=False,
          upx=False, console=False, icon=str(icon))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=app_name)
if sys.platform == 'darwin':
    app = BUNDLE(coll, name=app_name + '.app', icon=str(icon),
                 bundle_identifier='local.meetingdesk.web')

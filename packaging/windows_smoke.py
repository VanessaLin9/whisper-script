"""CI：使用固定語音樣本與臨時目錄，驗證 App 的匯入與轉錄流程。"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from _console import safe_console

from src.desktop.service import DesktopService, read_json


def smoke_transcription(bundle: Path, model: Path, audio: Path, *, timeout: int = 300) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.dict(os.environ, {
            'WHISPER_SCRIPT_CONFIG_DIR': str(root / 'config'),
            'WHISPER_SCRIPT_DATA_DIR': str(root / 'data'),
            'MEETING_RECORDS_DIR': str(root / 'meetings'),
        }):
            # 中文模型路徑與中文會議標題同時覆蓋 ANSI 字碼頁造成的路徑損壞。
            whisper_root = root / '中文模型'
            (whisper_root / 'models').mkdir(parents=True)
            shutil.copy2(model, whisper_root / 'models/ggml-tiny.bin')
            # 匯入及轉錄明確指定打包工具；內建工具查找由 exe 的 frozen --self-test 覆蓋。
            service = DesktopService(settings={
                'output_root': str(root / 'meetings'), 'whisper_root': str(whisper_root),
                'model': 'tiny', 'whisper_cli': str(bundle / 'whisper/build/bin/whisper-cli.exe'),
                'ffmpeg': str(bundle / 'bin/ffmpeg.exe'), 'ffprobe': str(bundle / 'bin/ffprobe.exe'),
            })
            meeting = service.import_audio(str(audio), '語音測試', '2026-12-02 10:00')['meeting']
            folder = Path(meeting['id'])
            events: list[dict] = []
            outcome: dict = {}
            done = threading.Event()

            def worker() -> None:
                try:
                    outcome['result'] = service.process(str(folder), progress=events.append)
                except Exception as exc:
                    outcome['error_type'] = type(exc).__name__
                finally:
                    done.set()

            threading.Thread(target=worker, daemon=True).start()
            if not done.wait(timeout):
                stage = events[-1]['stage'] if events else '未開始'
                raise RuntimeError(f'轉錄逾時：stage={stage}')

            state = read_json(folder / 'desktop_state.json')
            status = state.get('status', '未知')
            stage = events[-1]['stage'] if events else '未開始'
            if 'error_type' in outcome or status != 'prepared':
                raise RuntimeError(f"轉錄失敗：status={status}, stage={stage}, type={outcome.get('error_type', '未知')}")
            if not outcome.get('result', {}).get('meeting', {}).get('prepared'):
                raise RuntimeError(f'轉錄結果未完成：status={status}, stage={stage}')

            meta = read_json(folder / 'source_meta.json')
            output_base = folder / f"{meta['safe_stem']}_transcription"
            for suffix in ('txt', 'srt', 'json'):
                if not output_base.with_suffix(f'.{suffix}').is_file():
                    raise RuntimeError(f'未產生 {suffix} 逐字稿：status={status}, stage={stage}')


def main() -> None:
    safe_console()
    bundle = Path(os.environ['BUNDLE_DIR']).resolve()
    model = Path(os.environ['CI_MODEL']).resolve()
    audio = Path(os.environ['CI_SPEECH_SAMPLE']).resolve()
    subprocess.run([str(bundle / 'Meeting Desk Web.exe'), '--self-test'], check=True, timeout=30)
    for executable, flag in [('whisper/build/bin/whisper-cli.exe', '--help'), ('bin/ffmpeg.exe', '-version'), ('bin/ffprobe.exe', '-version')]:
        result = subprocess.run([str(bundle / executable), flag], capture_output=True, timeout=30)
        if result.returncode not in {0, 1} or not (result.stdout or result.stderr):
            raise RuntimeError(executable + ' 啟動失敗')
    smoke_transcription(bundle, model, audio)


if __name__ == '__main__':
    main()

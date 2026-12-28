"""Windows 交付的離線契約測試。"""
import ast
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging"))
import check_bundle, e2e_one_click, fetch_windows_deps, windows_build, public_hygiene, windows_smoke

ROOT = Path(__file__).resolve().parents[1]


class WindowsBuildTests(unittest.TestCase):
    def test_manifest_pins(self):
        data = json.loads((ROOT / 'packaging/dependencies.json').read_text(encoding="utf-8"))
        fetch_windows_deps.validate(data['windows_build'])
        language = data['windows_build']['traditional_chinese_isl']
        self.assertEqual(language['filename'], 'ChineseTraditional.isl')
        self.assertEqual(language['size'], 20022)
        self.assertEqual(language['sha256'], 'ab22b0ebf82969d1c9a7208e0e9f60e5119c0c95b9dacc00eb8e5582c7d3c604')
        speech = data['windows_build']['ci_speech_sample']
        self.assertEqual(speech, {
            'url': 'https://raw.githubusercontent.com/ggml-org/whisper.cpp/b5907/samples/jfk.wav',
            'size': 352078,
            'sha256': '59dfb9a4acb36fe2a2affc14bacbee2920ff435cb13cc314a08c13f66ba7860e',
            'filename': 'jfk.wav',
        })
        self.assertEqual(set(data['models']), {'small', 'medium'})
        with self.assertRaises(ValueError):
            bad = dict(data['windows_build'])
            bad['ffmpeg'] = {**bad['ffmpeg'], 'url': 'https://example.invalid/latest/ffmpeg.zip'}
            fetch_windows_deps.validate(bad)

    def test_fetch_file_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.bin'
            source.write_bytes(b'fixture')
            spec = {'filename': 'out.bin', 'url': source.as_uri(), 'size': 7,
                    'sha256': hashlib.sha256(b'fixture').hexdigest()}
            self.assertEqual(fetch_windows_deps.fetch(spec, root / 'out').read_bytes(), b'fixture')
            with self.assertRaises(ValueError):
                fetch_windows_deps.fetch({**spec, 'sha256': '0' * 64}, root / 'out')
            self.assertFalse((root / 'out/out.bin.partial').exists())

    def test_bundle_sources_and_precise_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ['pkg/README.md', 'pkg/tests_helper.dll', 'pkg/metadata.md']:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('ok', encoding="utf-8")
            self.assertEqual(check_bundle.check_bundle(root), [])
            for name in ['.env', '.env.production', '.local/a', 'desktop_settings.json',
                         'prompt_sources.json', 'prompt_notes/secret.md', 'tests/test.py',
                         'MeetingRecords/audio.wav', '.venv/bin/python', '.git/config', 'prompt-private.md']:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('private', encoding="utf-8")
            self.assertEqual(len(check_bundle.check_bundle(root)), 11)
            archive = root.parent / 'fixture-bundle.zip'
            try:
                with zipfile.ZipFile(archive, 'w') as z:
                    z.writestr('prompt_notes/private.md', 'x')
                self.assertEqual(len(check_bundle.check_bundle(archive)), 1)
                listing = root.parent / 'fixture-list.txt'
                listing.write_text('bin/ffmpeg.exe\n.env\n', encoding="utf-8")
                self.assertEqual(len(check_bundle.check_bundle(listing)), 1)
            finally:
                archive.unlink(missing_ok=True)
                listing.unlink(missing_ok=True)

    def test_ci_speech_sample_stays_out_of_bundle_and_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deps = root / 'build-deps'
            deps.mkdir()
            (deps / 'jfk.wav').write_bytes(b'CI speech fixture')
            (deps / 'MicrosoftEdgeWebview2Setup.exe').write_bytes(b'webview')
            with zipfile.ZipFile(deps / 'whisper-bin-x64.zip', 'w') as archive:
                archive.writestr('Release/whisper-cli.exe', b'cli')
                archive.writestr('Release/whisper.dll', b'dll')
                archive.writestr('Release/ggml-cpu.dll', b'cpu')
            with zipfile.ZipFile(deps / 'ffmpeg-win64.zip', 'w') as archive:
                for name in ('bin/ffmpeg.exe', 'bin/ffprobe.exe', 'LICENSE.txt'):
                    archive.writestr('ffmpeg/' + name, b'fixture')
            bundle = root / 'bundle'
            bundle.mkdir()
            windows_build.copy_inputs(bundle, deps)
            self.assertTrue((bundle / 'whisper/build/bin/ggml-cpu.dll').is_file())
            self.assertFalse(any(path.suffix.lower() == '.wav' for path in bundle.rglob('*')))
            output = root / 'bundle.zip'
            windows_build.make_zip(bundle, output)
            with zipfile.ZipFile(output) as archive:
                self.assertFalse(any(name.lower().endswith('.wav') for name in archive.namelist()))

    def test_version_and_notes_hygiene(self):
        self.assertEqual(windows_build.version('refs/tags/v1.2.3', 'a' * 40), ('1.2.3', '1.2.3'))
        self.assertEqual(windows_build.version('refs/tags/v1.2.3.rc1', 'a' * 40), ('1.2.3.rc1', '1.2.3'))
        self.assertEqual(windows_build.version('refs/heads/main', 'a' * 40), ('0.0.0-dev-aaaaaaa', '0.0.0'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sums = root / 'SHA256SUMS.txt'
            sums.write_text('a' * 64 + '  installer.exe\n', encoding="utf-8")
            notes = root / 'notes.md'
            windows_build.release_notes(ROOT / 'packaging/release-notes-template.md', sums, '1.2.3', notes)
            self.assertEqual(public_hygiene.check_file(notes), [])
            notes.write_text('https://not' + 'ion.so/private', encoding="utf-8")
            self.assertTrue(public_hygiene.check_file(notes))

    def test_workflow_rules(self):
        text = (ROOT / '.github/workflows/windows-build.yml').read_text(encoding="utf-8")
        self.assertIn('workflow_dispatch:', text)
        self.assertIn("- 'v*'", text)
        self.assertNotIn('pull_request_target:', text)
        self.assertIn('contents: read', text)
        self.assertIn('contents: write', text)
        self.assertIn("if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')", text)
        self.assertIn("$builderDir = Join-Path $env:RUNNER_TEMP 'meeting-desk-builder-6.7.4'", text)
        self.assertIn("$iscc = Join-Path $builderDir 'ISCC.exe'", text)
        self.assertNotIn('Get-Command ISCC.exe', text)
        self.assertIn('TRADITIONAL_CHINESE_ISL', text)
        self.assertIn('python packaging/fetch_windows_deps.py --output build-deps', text)
        self.assertIn('(Resolve-Path build-deps/jfk.wav).Path', text)
        self.assertIn('--draft', text)
        self.assertIn('retention-days: 14', text)
        self.assertEqual(text.count("PYTHONUTF8: '1'"), 2)
        self.assertEqual(text.count("PYTHONIOENCODING: 'utf-8'"), 2)
        self.assertIn('Get-Content release/bundle-files.txt -Encoding utf8', text)
        self.assertIn('Get-Content release/installer-files.txt -Encoding utf8', text)
        self.assertIn('RELEASE_TAG: ${{ github.ref_name }}', text)
        self.assertIn('./packaging/windows_install_test.ps1', text)
        self.assertIn('python packaging/e2e_one_click.py --mode both --exe', text)
        self.assertIn('if ($LASTEXITCODE -eq 3)', text)
        self.assertIn('--audio build-deps/jfk.wav', text)
        self.assertLess(text.index('實際安裝、首次啟動與解除安裝'), text.index('一鍵轉錄端到端（打包版）'))
        self.assertLess(text.index('一鍵轉錄端到端（打包版）'), text.index('免安裝 zip 與 SHA-256'))
        self.assertLess(text.index('實際安裝、首次啟動與解除安裝'), text.index('actions/upload-artifact@'))
        self.assertNotIn('gh release create ${{', text)
        import re
        for action in re.findall(r'uses:\s*(\S+)', text):
            self.assertRegex(action, r'@[0-9a-f]{40}$')

    def test_e2e_output_and_log_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meetings = root / 'meetings'
            folder = meetings / 'example'
            folder.mkdir(parents=True)
            raw, srt, log = folder / 'raw.txt', folder / 'subtitles.srt', root / 'log.txt'
            raw.write_text('Review agenda tomorrow.', encoding='utf-8')
            srt.write_text('1\n00:00:00,000 --> 00:00:01,000\nReview agenda tomorrow.\n', encoding='utf-8')
            log.write_text('backend CPU', encoding='utf-8')
            result = {'ok': True, 'backend': 'CPU', 'meeting': {'id': str(folder)},
                      'files': {'raw': str(raw), 'srt': str(srt)}}
            self.assertEqual(e2e_one_click.check_outputs(result, meetings), raw)
            e2e_one_click.check_log(raw, [log])
            log.write_text('agenda', encoding='utf-8')
            with self.assertRaises(e2e_one_click.CheckFailed):
                e2e_one_click.check_log(raw, [log])
            srt.write_text('   ', encoding='utf-8')
            with self.assertRaises(e2e_one_click.CheckFailed):
                e2e_one_click.check_outputs(result, meetings)

    def test_installer_round_trip_checks_first_run_and_keeps_model(self):
        script = (ROOT / 'packaging/windows_install_test.ps1').read_text(encoding="utf-8")
        for required in ('/VERYSILENT', '--self-test', '--expect-first-run',
                         'Meeting Desk Web.exe', 'whisper\\build\\bin\\whisper-cli.exe',
                         'bin\\ffmpeg.exe', 'THIRD_PARTY_LICENSES.txt', 'FFmpeg-LICENSE.txt',
                         'unins000.exe', 'HKCU:', 'ProcessStartInfo', 'ArgumentList.Add',
                         'WaitForExit', 'WHISPER_SCRIPT_CONFIG_DIR', 'WHISPER_SCRIPT_DATA_DIR',
                         'Test-Path $model -PathType Leaf', 'Remove-Item $model',
                         'Get-Content $installLog -Tail 50'):
            self.assertIn(required, script)
        self.assertNotIn('/CURRENTUSER', script)
        self.assertNotIn('Start-Job', script)

    def test_installer_uses_external_traditional_chinese_and_precise_model_cleanup(self):
        text = (ROOT / 'packaging/windows/meeting_desk.iss').read_text(encoding="utf-8")
        self.assertIn('Source: "{#BundleDir}\\*"; DestDir: "{app}"', text)
        self.assertIn('MessagesFile: "{#TraditionalChineseIsl}"', text)
        self.assertIn('ArchitecturesAllowed=x64compatible', text)
        self.assertIn('PrivilegesRequired=lowest', text)
        self.assertIn('UninstallDisplayName=Meeting Desk', text)
        self.assertIn('{autoprograms}', text)
        self.assertIn('{autodesktop}', text)
        self.assertIn('chinesetraditional.DesktopShortcut=', text)
        self.assertNotIn('compiler:Default.isl', text)
        self.assertIn('if not UninstallSilent then', text)
        self.assertIn('MB_YESNO or MB_DEFBUTTON2', text)
        self.assertNotIn('InitializeUninstall', text)
        self.assertLess(text.index('if CurUninstallStep = usUninstall then'),
                        text.index("DeleteModels := MsgBox(ExpandConstant('{cm:DeleteModels}')"))
        self.assertLess(text.index("DeleteModels := MsgBox(ExpandConstant('{cm:DeleteModels}')"),
                        text.index('if (CurUninstallStep = usPostUninstall) and DeleteModels then'))
        self.assertIn('DeleteModels := False;', text.split('if CurUninstallStep = usUninstall then', 1)[1]
                      .split('if not UninstallSilent then', 1)[0])
        for pattern in ('ggml-*.bin', 'ggml-*.bin.verified.json',
                        'ggml-*.bin.verified.json.tmp', 'ggml-*.bin.part'):
            self.assertIn("'" + pattern + "'", text)

    def test_smoke_uses_ci_speech_sample_without_speech_api(self):
        text = (ROOT / 'packaging/windows_smoke.py').read_text(encoding="utf-8")
        self.assertNotIn('lavfi', text)
        self.assertIn("os.environ['CI_SPEECH_SAMPLE']", text)
        self.assertIn("('bin/ffmpeg.exe', '-version')", text)
        self.assertNotIn('System.Speech', text)
        self.assertIn('service.import_audio(', text)
        self.assertIn('service.process(', text)
        self.assertNotIn('build_whisper_command', text)
        for suffix in ('txt', 'srt', 'json'):
            self.assertIn("('txt', 'srt', 'json')", text)

    def test_packaging_entrypoints_make_console_safe(self):
        for path in (ROOT / 'packaging').glob('*.py'):
            if path.name == '_console.py':
                continue
            with self.subTest(script=path.name):
                tree = ast.parse(path.read_text(encoding='utf-8'))
                if path.name == 'entry.py':
                    self.assertTrue(any(isinstance(node, ast.Call) and
                                        isinstance(node.func, ast.Name) and node.func.id == 'safe_console'
                                        for node in ast.walk(tree)))
                    continue
                main = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'main'), None)
                self.assertIsNotNone(main)
                self.assertIsInstance(main.body[0], ast.Expr)
                self.assertIsInstance(main.body[0].value, ast.Call)
                self.assertEqual(main.body[0].value.func.id, 'safe_console')

    def test_text_subprocesses_pin_utf8(self):
        for folder in ('src', 'packaging'):
            for path in (ROOT / folder).rglob('*.py'):
                with self.subTest(script=str(path.relative_to(ROOT))):
                    tree = ast.parse(path.read_text(encoding='utf-8'))
                    for node in ast.walk(tree):
                        if not isinstance(node, ast.Call):
                            continue
                        keywords = {item.arg: item.value for item in node.keywords if item.arg}
                        if not any(key in keywords for key in ('text', 'universal_newlines', 'encoding')):
                            continue
                        if not isinstance(node.func, ast.Attribute) or node.func.attr not in ('run', 'Popen', 'check_output'):
                            continue
                        self.assertIn('encoding', keywords)
                        self.assertEqual(ast.literal_eval(keywords['encoding']), 'utf-8')
                        self.assertIn('errors', keywords)
                        self.assertEqual(ast.literal_eval(keywords['errors']), 'replace')
        runner = (ROOT / 'src/transcription/subprocess_runner.py').read_text(encoding='utf-8')
        self.assertIn('"encoding": "utf-8"', runner)
        self.assertIn('"errors": "replace"', runner)

    @unittest.skipIf(os.name == 'nt', '此案例使用 POSIX Bash 假執行檔；Windows 真實執行檔由後續無畫面煙霧測試驗證')
    def test_smoke_transcription_offline_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / 'bundle'
            for source, destination in (
                ('ffmpeg', 'bin/ffmpeg.exe'),
                ('ffprobe', 'bin/ffprobe.exe'),
                ('whisper-cli', 'whisper/build/bin/whisper-cli.exe'),
            ):
                target = bundle / destination
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / 'tests/fake_bin' / source, target)
                target.chmod(0o755)
            model = root / 'fake-model.bin'
            model.write_bytes(b'fake model')
            audio = root / 'fake-speech.wav'
            audio.write_bytes(b'RIFF....WAVEfmt fake speech')
            windows_smoke.smoke_transcription(bundle, model, audio, timeout=10)
            with patch.dict(os.environ, {'FAIL_WHISPER': '1'}):
                with self.assertRaisesRegex(RuntimeError, 'status=failed, stage=transcribe') as error:
                    windows_smoke.smoke_transcription(bundle, model, audio, timeout=10)
            self.assertNotIn(str(root), str(error.exception))


if __name__ == '__main__':
    unittest.main()

"""提示詞搬移只操作暫存資料，不接觸本機筆記或網路。"""
import hashlib
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from src import prompt_transfer as transfer
from src.prompt_profiles import _front_matter, load_prompt_profiles


class PromptTransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        self.target = self.base / 'target'

    def note(self, key='example', title='範例', extra='', body='保留原意。\n'):
        return f'---\nkey: {key}\ntitle: {title}\n{extra}---\n\n{body}'.encode('utf-8')

    def write(self, name='example.md', **kwargs):
        (self.source / name).write_bytes(self.note(**kwargs))

    def archive(self, entries):
        path = self.base / 'input.zip'
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries:
                archive.writestr(name, data)
        return path

    def apply(self, source=None, **kwargs):
        source = source or self.source
        preview = transfer.import_prompts(self.target, source, **kwargs)
        result = transfer.import_prompts(self.target, source, dry_run=False,
                                         preview_token=preview['preview_token'], **kwargs)
        return preview, result

    def test_export_manifest_sanitizes_only_source_fields_and_never_overwrites(self):
        original = self.note(extra='source: example-page-id\npage_id: example-page-id\nsynced_at: sample-date\ncustom: keep\n')
        (self.source / 'different-name.md').write_bytes(original)
        (self.source / '.env').write_text('FAKE_VALUE=example')
        (self.source / 'prompt_sources.json').write_text('{}')
        (self.source / 'invalid.md').write_text('沒有 front matter')
        destination = self.base / 'export.zip'
        result = transfer.export_prompts(self.source, destination)
        self.assertEqual(result['count'], 1)
        self.assertEqual(len(result['skipped']), 1)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(set(archive.namelist()), {'example.md', 'manifest.json'})
            data = archive.read('example.md')
            self.assertEqual(data, original.replace(b'source: example-page-id\n', b'').replace(b'page_id: example-page-id\n', b''))
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['format_version'], 1)
            self.assertTrue(manifest['exported_at'])
            self.assertEqual(manifest['files'], [{'name':'example.md', 'sha256':hashlib.sha256(data).hexdigest()}])
        before = destination.read_bytes()
        with self.assertRaisesRegex(ValueError, '已存在'):
            transfer.export_prompts(self.source, destination)
        self.assertEqual(destination.read_bytes(), before)
        self.assertEqual((self.source / 'different-name.md').read_bytes(), original)

    def test_dry_run_no_writes_and_apply_requires_matching_preview(self):
        self.write(extra='source: example-page-id\npage_id: example-page-id\n')
        preview = transfer.import_prompts(self.target, self.source)
        self.assertEqual(preview['items'][0]['key'], 'example')
        self.assertEqual(preview['items'][0]['title'], '範例')
        self.assertEqual(preview['counts'], {'new':1, 'conflict':0, 'invalid':0})
        self.assertFalse(self.target.exists())
        with self.assertRaisesRegex(ValueError, '先預覽'):
            transfer.import_prompts(self.target, self.source, dry_run=False)
        self.assertFalse(self.target.exists())
        _, result = self.apply()
        self.assertEqual(result['imported'], ['example'])
        metadata = _front_matter((self.target / 'example.md').read_text())
        self.assertEqual(metadata['source'], 'imported')
        self.assertNotIn('page_id', metadata)
        self.assertIn('example', load_prompt_profiles(self.target))

    def test_preview_change_in_source_options_or_target_requires_new_preview(self):
        self.write()
        preview = transfer.import_prompts(self.target, self.source)
        (self.source / 'example.md').write_bytes(self.note(body='內容變更'))
        with self.assertRaisesRegex(ValueError, '重新預覽'):
            transfer.import_prompts(self.target, self.source, dry_run=False, preview_token=preview['preview_token'])
        preview = transfer.import_prompts(self.target, self.source)
        with self.assertRaisesRegex(ValueError, '重新預覽'):
            transfer.import_prompts(self.target, self.source, dry_run=False, on_conflict='rename', preview_token=preview['preview_token'])
        self.target.mkdir()
        (self.target / 'example.md').write_bytes(self.note())
        with self.assertRaisesRegex(ValueError, '重新預覽'):
            transfer.import_prompts(self.target, self.source, dry_run=False, preview_token=preview['preview_token'])

    def test_conflicts_skip_or_rename_and_existing_filename_is_protected(self):
        self.write()
        self.target.mkdir()
        existing = self.note(key='example')
        (self.target / 'other-name.md').write_bytes(existing)
        (self.target / 'example-2.md').write_bytes(b'legacy note')
        preview, result = self.apply()
        self.assertEqual(preview['counts']['conflict'], 1)
        self.assertEqual(result['imported'], [])
        preview, result = self.apply(on_conflict='rename')
        self.assertEqual(preview['items'][0]['target_key'], 'example-3')
        self.assertEqual(result['imported'], ['example-3'])
        self.assertEqual(_front_matter((self.target / 'example-3.md').read_text())['key'], 'example-3')
        self.assertEqual((self.target / 'other-name.md').read_bytes(), existing)
        self.assertEqual((self.target / 'example-2.md').read_bytes(), b'legacy note')

    def test_duplicate_keys_within_batch_and_long_renamed_key(self):
        key = 'a' * 64
        self.write('one.md', key=key)
        self.write('two.md', key=key)
        preview, result = self.apply(on_conflict='rename')
        self.assertEqual(preview['counts'], {'new':1, 'conflict':1, 'invalid':0})
        self.assertEqual(len(result['imported'][1]), 64)
        self.assertTrue(result['imported'][1].endswith('-2'))

    def test_invalid_front_matter_utf8_keys_and_size(self):
        invalid = [b'no front matter', b'---\nkey: example\n', b'\xff', self.note(key='new'),
                   self.note(key='../bad'), self.note(key='UPPER'), self.note(key='a' * 65),
                   self.note(key='con'), b'x' * (transfer.MAX_FILE_SIZE + 1)]
        for index, data in enumerate(invalid):
            (self.source / f'invalid-{index}.md').write_bytes(data)
        preview, result = self.apply()
        self.assertEqual(preview['counts']['invalid'], len(invalid))
        self.assertTrue(all(item['reason'] for item in preview['items']))
        self.assertEqual(result['imported'], [])
        self.assertFalse(self.target.exists())

    def test_zip_slip_absolute_windows_paths_and_symlink_are_invalid(self):
        link = zipfile.ZipInfo('linked.md')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        source = self.archive([(name, self.note()) for name in ('../escaped.md', '/absolute.md', 'C:\\escape.md', 'nested/inside.md')]
                              + [(link, b'example.md'), ('good.md', self.note())])
        preview, result = self.apply(source)
        self.assertEqual(preview['counts'], {'new':1, 'conflict':0, 'invalid':5})
        self.assertEqual(result['imported'], ['example'])
        self.assertFalse((self.base / 'escaped.md').exists())
        self.assertEqual(list(self.target.glob('*.md')), [self.target / 'example.md'])

    def test_directory_symlinks_and_destination_symlinks_not_followed(self):
        external = self.base / 'external.md'
        external.write_bytes(self.note())
        (self.source / 'link.md').symlink_to(external)
        preview = transfer.import_prompts(self.target, self.source)
        self.assertEqual(preview['counts']['invalid'], 1)
        self.target.mkdir()
        (self.target / 'example.md').symlink_to(external)
        (self.source / 'link.md').unlink()
        self.write()
        _, result = self.apply()
        self.assertEqual(result['imported'], [])
        self.assertEqual(external.read_bytes(), self.note())
        source_link = self.base / 'source-link'
        source_link.symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, '符號連結'):
            transfer.import_prompts(self.target, source_link)

    def test_manifest_hash_mismatch_and_malformed_manifests_are_invalid(self):
        data = self.note()
        manifests = [b'not json', b'[]', b'{"format_version":2,"files":[]}',
                     json.dumps({'format_version':1, 'files':[{'name':'example.md','sha256':'0' * 64}]}).encode(),
                     b'{"format_version":1,"files":[]}']
        for manifest in manifests:
            with self.subTest(manifest=manifest):
                source = self.archive([('example.md', data), ('manifest.json', manifest)])
                preview, result = self.apply(source)
                self.assertEqual(preview['counts']['invalid'], 1)
                self.assertEqual(result['imported'], [])
                self.assertFalse(self.target.exists())

    def test_file_count_and_total_size_limits(self):
        source = self.archive([(f'{i}.md', self.note()) for i in range(transfer.MAX_FILES + 2)])
        with self.assertRaisesRegex(ValueError, '數量過多'):
            transfer.import_prompts(self.target, source)
        source = self.archive([(f'{i}.md', b'x' * transfer.MAX_FILE_SIZE) for i in range(33)])
        with self.assertRaisesRegex(ValueError, '總量'):
            transfer.import_prompts(self.target, source)
        source = self.archive([('big.md', b'x' * (transfer.MAX_FILE_SIZE + 1))])
        preview = transfer.import_prompts(self.target, source)
        self.assertEqual(preview['counts']['invalid'], 1)
        self.assertFalse(self.target.exists())

    def test_roundtrip_preserves_body_and_remaining_front_matter_bytes(self):
        original = self.note(extra='custom: keep\nsource: example-page-id\npage_id: example-page-id\n').replace(b'\n', b'\r\n')
        (self.source / 'example.md').write_bytes(original)
        destination = self.base / 'export.zip'
        transfer.export_prompts(self.source, destination)
        _, result = self.apply(destination)
        imported = (self.target / 'example.md').read_bytes()
        self.assertEqual(imported, original.replace(b'source: example-page-id\r\n', b'').replace(b'page_id: example-page-id\r\n', b'').replace(b'custom: keep\r\n', b'custom: keep\r\nsource: imported\r\n'))
        destination2 = self.base / 'again.zip'
        transfer.export_prompts(self.target, destination2)
        with zipfile.ZipFile(destination) as first, zipfile.ZipFile(destination2) as second:
            self.assertEqual(first.read('example.md'), second.read('example.md'))
        self.assertEqual(result['imported'], ['example'])

    def test_template_info_and_repeat_do_not_overwrite(self):
        self.assertEqual(transfer.prompts_info(self.target)['count'], 0)
        self.assertFalse(self.target.exists())
        first = transfer.create_prompt_template(self.target)
        original = Path(first['path']).read_bytes()
        second = transfer.create_prompt_template(self.target)
        self.assertEqual((first['key'], second['key']), ('my-prompt', 'my-prompt-2'))
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assertEqual(transfer.prompts_info(self.target)['count'], 2)
        self.assertEqual(load_prompt_profiles(self.target)['my-prompt']['title'], first['title'])
        with self.assertRaisesRegex(ValueError, '已存在'):
            transfer._publish(Path(first['path']), b'changed')
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assertEqual(list(self.target.glob('.prompt-*')), [self.target / '.prompt-transfer.lock'])

    def test_failed_atomic_replace_cleans_temporary_and_reserved_files(self):
        self.write()
        self.target.mkdir()
        path = self.target / 'example.md'
        with patch('src.prompt_transfer.os.replace', side_effect=OSError('模擬寫入失敗')):
            with self.assertRaises(OSError):
                transfer._publish(path, self.note())
        self.assertFalse(path.exists())
        self.assertEqual(list(self.target.iterdir()), [])
        destination = self.base / 'export.zip'
        with patch('src.prompt_transfer.os.replace', side_effect=OSError('模擬寫入失敗')):
            with self.assertRaises(OSError):
                transfer.export_prompts(self.source, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(list(self.base.glob('.prompt-export-*')), [])

    def test_relative_paths_and_invalid_options_rejected(self):
        for source in ('relative', '', None):
            with self.assertRaisesRegex(ValueError, '絕對路徑'):
                transfer.import_prompts(self.target, source)
            with self.assertRaisesRegex(ValueError, '絕對路徑'):
                transfer.export_prompts(self.source, source)
        for options in ({'dry_run':'false'}, {'on_conflict':'overwrite'}):
            with self.assertRaises(ValueError):
                transfer.import_prompts(self.target, self.source, **options)

    def test_platform_directory_opener_uses_os_boundary_only(self):
        from src.platform_support import open_directory
        with patch('src.platform_support.is_windows', return_value=True), \
             patch.object(os, 'startfile', create=True) as start:
            open_directory(self.source)
            start.assert_called_once_with(str(self.source.resolve()))
        for mac, command in ((True, 'open'), (False, 'xdg-open')):
            with patch('src.platform_support.is_windows', return_value=False), \
                 patch('src.platform_support.is_macos', return_value=mac), \
                 patch('src.platform_support.subprocess.run') as run:
                open_directory(self.source)
                run.assert_called_once_with([command, str(self.source.resolve())], check=True)


if __name__ == '__main__':
    unittest.main()

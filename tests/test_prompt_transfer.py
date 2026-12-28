"""提示詞搬移只操作暫存資料，不接觸本機筆記或網路。"""
import hashlib
import json
import os
import stat
import tempfile
import unicodedata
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

    def test_replace_new_opens_reserved_file_in_binary_mode(self):
        fake_binary = 1 << 28
        real_binary = getattr(os, 'O_BINARY', 0)
        real_open = os.open
        opened = []

        def tracked_open(path, flags, *args):
            opened.append(flags)
            return real_open(path, (flags & ~fake_binary) | real_binary, *args)

        temporary = self.base / 'temporary'
        destination = self.base / 'destination'
        temporary.write_bytes(b'content')
        with patch.object(os, 'O_BINARY', fake_binary, create=True), \
             patch('src.prompt_transfer.os.open', side_effect=tracked_open):
            transfer._replace_new(str(temporary), destination)

        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0] & fake_binary)
        self.assertEqual(destination.read_bytes(), b'content')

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

    def export(self, destination, **kwargs):
        preview = transfer.export_prompts(self.source, destination, **kwargs)
        return transfer.export_prompts(self.source, destination, dry_run=False,
                                       preview_token=preview['preview_token'], **kwargs)

    def test_export_manifest_sanitizes_sync_fields_and_never_overwrites(self):
        original = self.note(extra='source: example-page-id\npage_id: example-page-id\nsynced_at: sample-date\ncustom: keep\n')
        (self.source / 'different-name.md').write_bytes(original)
        (self.source / '.env').write_text('FAKE_VALUE=example')
        (self.source / 'prompt_sources.json').write_text('{}')
        (self.source / 'invalid.md').write_bytes(b'\xff')
        destination = self.base / 'export.zip'
        result = self.export(destination)
        self.assertEqual(result['count'], 1)
        self.assertEqual(len(result['skipped']), 1)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(set(archive.namelist()), {'example.md', 'manifest.json'})
            data = archive.read('example.md')
            self.assertEqual(data, original.replace(b'source: example-page-id\n', b'').replace(b'page_id: example-page-id\n', b'').replace(b'synced_at: sample-date\n', b''))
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
        invalid = [b'\xff', self.note(key='new'),
                   self.note(key='../bad'), self.note(key='a' * 65),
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
        self.export(destination)
        _, result = self.apply(destination)
        imported = (self.target / 'example.md').read_bytes()
        self.assertEqual(imported, original.replace(b'source: example-page-id\r\n', b'').replace(b'page_id: example-page-id\r\n', b'').replace(b'custom: keep\r\n', b'custom: keep\r\nsource: imported\r\n'))
        destination2 = self.base / 'again.zip'
        preview = transfer.export_prompts(self.target, destination2)
        transfer.export_prompts(self.target, destination2, dry_run=False, preview_token=preview['preview_token'])
        with zipfile.ZipFile(destination) as first, zipfile.ZipFile(destination2) as second:
            self.assertEqual(first.read('example.md'), second.read('example.md'))
        self.assertEqual(result['imported'], ['example'])

    def test_export_warning_requires_preview_and_can_exclude_or_include(self):
        fake_id = '0' * 31 + '1'
        body = ('https://not' + 'ion.site/example\n' + fake_id + '\n' +
                'sk-' + 'FAKE_TEST_ONLY' + '\npassword=FAKE_TEST_ONLY\n' +
                '/Users/example/notes\n' + 'a' * 64 + '\n')
        self.write('sensitive.md', key='sensitive', title='敏感範例', body=body)
        self.write('safe.md', key='safe', title='安全範例')
        destination = self.base / 'warnings.zip'
        preview = transfer.export_prompts(self.source, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(preview['count'], 2)
        self.assertEqual({c['category'] for c in preview['warnings'][0]['categories']},
                         {'Notion 連結或頁面 ID', '疑似金鑰或 token', '本機絕對路徑'})
        notion_count = next(c['count'] for c in preview['warnings'][0]['categories']
                            if c['category'] == 'Notion 連結或頁面 ID')
        self.assertEqual(notion_count, 2)  # 64 位雜湊不應算成兩個頁面 ID。
        self.assertNotIn('FAKE_TEST_ONLY', str(preview))
        self.assertNotIn(fake_id, str(preview))
        with self.assertRaisesRegex(ValueError, '先預覽'):
            transfer.export_prompts(self.source, destination, dry_run=False)
        self.assertFalse(destination.exists())
        exclude = transfer.export_prompts(self.source, destination, on_warning='exclude')
        with self.assertRaisesRegex(ValueError, '重新預覽'):
            transfer.export_prompts(self.source, destination, on_warning='exclude', dry_run=False,
                                    preview_token=preview['preview_token'])
        result = transfer.export_prompts(self.source, destination, on_warning='exclude', dry_run=False,
                                         preview_token=exclude['preview_token'])
        self.assertEqual(result['count'], 1)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(set(archive.namelist()), {'safe.md', 'manifest.json'})
        all_destination = self.base / 'all.zip'
        self.export(all_destination)
        with zipfile.ZipFile(all_destination) as archive:
            self.assertIn('sensitive.md', archive.namelist())

    def test_warning_masks_credentials_in_prompt_title(self):
        self.write(title='password=FAKE_TEST_ONLY')
        preview = transfer.export_prompts(self.source, self.base / 'masked.zip')
        self.assertEqual(preview['warnings'][0]['title'], '（已遮蔽敏感名稱）')
        self.assertNotIn('FAKE_TEST_ONLY', str(preview))

    def test_warning_scans_exported_content_after_sync_fields_are_removed(self):
        fake_id = '0' * 32
        self.write('sync.md', key='sync', extra=f'source: notion\npage_id: {fake_id}\nsynced_at: sample-date\n')
        self.write('body.md', key='body', body=f'內文頁面 ID：{fake_id}\n')
        preview = transfer.export_prompts(self.source, self.base / 'sync.zip', on_warning='exclude')
        self.assertEqual([item['key'] for item in preview['warnings']], ['body'])
        self.assertEqual(preview['count'], 1)
        self.export(self.base / 'sync-all.zip')
        with zipfile.ZipFile(self.base / 'sync-all.zip') as archive:
            self.assertNotIn(fake_id, archive.read('sync.md').decode())

    def test_unicode_and_space_keys_roundtrip_with_legacy_filenames(self):
        self.write('chinese.md', key='週報')
        self.write('space.md', key='my prompt')
        (self.source / '週會提示.md').write_text('舊筆記內容', encoding='utf-8')
        (self.source / 'old prompt.md').write_text('舊筆記內容', encoding='utf-8')
        keys = {'週報', 'my prompt', '週會提示', 'old prompt'}
        self.assertTrue(keys <= load_prompt_profiles(self.source).keys())
        destination = self.base / 'unicode.zip'
        result = self.export(destination)
        self.assertEqual(result['count'], 4)
        self.assertEqual(result['skipped'], [])
        _, imported = self.apply(destination)
        self.assertEqual(set(imported['imported']), keys)
        self.assertTrue(keys <= load_prompt_profiles(self.target).keys())

    def test_unsafe_keys_and_filenames_are_rejected(self):
        invalid_keys = ('New', 'CON', 'PrN', 'COM9', 'LPT1', 'con ', 'a/b', 'a\\b',
                        '..', 'end ', ' start', 'end.', 'a:b', 'a\x01b', 'a<b', 'a>b',
                        'a"b', 'a|b', 'a?b', 'a*b')
        for key in invalid_keys:
            with self.subTest(key=key):
                archive = self.archive([('safe.md', self.note(key=key))])
                self.assertEqual(transfer.import_prompts(self.target, archive)['counts']['invalid'], 1)
        for filename in ('CON.md', 'New.md', 'end .md', 'a:b.md'):
            with self.subTest(filename=filename):
                archive = self.archive([(filename, self.note(key='safe'))])
                self.assertEqual(transfer.import_prompts(self.target, archive)['counts']['invalid'], 1)

    def test_nfc_nfd_keys_collide_and_rename_stays_within_limit(self):
        composed = 'é'
        decomposed = unicodedata.normalize('NFD', composed)
        self.write('single.md', key=decomposed)
        self.export(self.base / 'nfd.zip')
        self.apply(self.base / 'nfd.zip')
        self.assertIn(decomposed, load_prompt_profiles(self.target))
        (self.source / 'single.md').unlink()
        self.write('first.md', key=composed)
        self.write('second.md', key=decomposed)
        preview = transfer.export_prompts(self.source, self.base / 'collision.zip')
        self.assertEqual(preview['count'], 1)
        self.assertEqual(preview['skipped'][0]['reason'], 'key 重複。')
        (self.target / f'{composed}.md').write_bytes(self.note(key=composed))
        archive = self.archive([(f'{decomposed}.md', self.note(key=decomposed))])
        conflict = transfer.import_prompts(self.target, archive, on_conflict='rename')
        self.assertEqual(conflict['counts']['conflict'], 1)
        self.assertEqual(conflict['items'][0]['target_key'], f'{composed}-2')
        long_key = '週' * 64
        (self.target / f'{long_key}.md').write_bytes(self.note(key=long_key))
        archive = self.archive([(f'{long_key}.md', self.note(key=long_key))])
        renamed = transfer.import_prompts(self.target, archive, on_conflict='rename')
        self.assertEqual(len(renamed['items'][0]['target_key']), 64)
        self.assertTrue(renamed['items'][0]['target_key'].endswith('-2'))

    def test_export_change_after_preview_requires_new_preview(self):
        self.write()
        destination = self.base / 'changed.zip'
        preview = transfer.export_prompts(self.source, destination)
        self.write(body='變更後內容')
        with self.assertRaisesRegex(ValueError, '重新預覽'):
            transfer.export_prompts(self.source, destination, dry_run=False,
                                    preview_token=preview['preview_token'])
        self.assertFalse(destination.exists())

    def test_legacy_and_uppercase_keys_roundtrip_without_key_change(self):
        (self.source / 'OldNote.md').write_text('舊格式內容', encoding='utf-8')
        self.write('different.md', key='UpperKey', title='大寫標題')
        self.assertIn('OldNote', load_prompt_profiles(self.source))
        self.assertIn('UpperKey', load_prompt_profiles(self.source))
        destination = self.base / 'legacy.zip'
        result = self.export(destination)
        self.assertEqual(result['count'], 2)
        self.assertEqual(result['skipped'], [])
        _, imported = self.apply(destination)
        self.assertEqual(set(imported['imported']), {'OldNote', 'UpperKey'})
        self.assertIn('OldNote', load_prompt_profiles(self.target))
        self.assertIn('UpperKey', load_prompt_profiles(self.target))
        self.assertIn('舊格式內容', (self.target / 'OldNote.md').read_text())

    def test_unclosed_front_matter_uses_filename_like_app(self):
        (self.source / 'Unclosed.md').write_text('---\nkey: ignored\n舊格式內容', encoding='utf-8')
        self.assertIn('Unclosed', load_prompt_profiles(self.source))
        destination = self.base / 'unclosed.zip'
        self.export(destination)
        self.apply(destination)
        self.assertIn('Unclosed', load_prompt_profiles(self.target))
        self.assertIn('key: ignored', (self.target / 'Unclosed.md').read_text())

    def test_case_insensitive_conflicts_and_reserved_names(self):
        self.write('one.md', key='Example')
        self.write('two.md', key='example')
        destination = self.base / 'case.zip'
        preview = transfer.export_prompts(self.source, destination)
        self.assertEqual(preview['count'], 1)
        self.assertEqual(preview['skipped'][0]['reason'], 'key 重複。')
        self.target.mkdir()
        (self.target / 'EXAMPLE.md').write_bytes(self.note(key='EXAMPLE'))
        archive = self.archive([('example.md', self.note())])
        imported = transfer.import_prompts(self.target, archive)
        self.assertEqual(imported['counts']['conflict'], 1)
        for key in ('New', 'CON', 'PrN', 'COM9', 'LPT1'):
            self.assertEqual(transfer.import_prompts(self.target, self.archive([('bad.md', self.note(key=key))]))['counts']['invalid'], 1)

    def test_friendly_io_errors_do_not_expose_system_details(self):
        self.write()
        missing = self.base / 'missing' / 'export.zip'
        with self.assertRaisesRegex(ValueError, '匯出位置的資料夾不存在') as error:
            transfer.export_prompts(self.source, missing)
        self.assertNotIn('.prompt-export-', str(error.exception))
        with self.assertRaisesRegex(ValueError, '已存在'):
            transfer.export_prompts(self.source, self.source)
        destination = self.base / 'permission.zip'
        preview = transfer.export_prompts(self.source, destination)
        with patch('src.prompt_transfer.tempfile.mkstemp', side_effect=PermissionError('PRIVATE_PATH')):
            with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案') as error:
                transfer.export_prompts(self.source, destination, dry_run=False, preview_token=preview['preview_token'])
        self.assertNotIn('PRIVATE_PATH', str(error.exception))
        with patch('src.prompt_transfer._entries', side_effect=PermissionError('PRIVATE_SOURCE')):
            with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案') as error:
                transfer.import_prompts(self.target, self.source)
        self.assertNotIn('PRIVATE_SOURCE', str(error.exception))
        archive = self.archive([('example.md', self.note())])
        import_preview = transfer.import_prompts(self.target, archive)
        with patch('src.prompt_transfer._publish', side_effect=OSError('PRIVATE_DISK')):
            with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案') as error:
                transfer.import_prompts(self.target, archive, dry_run=False,
                                        preview_token=import_preview['preview_token'])
        self.assertNotIn('PRIVATE_DISK', str(error.exception))

    def test_template_info_and_repeat_do_not_overwrite(self):
        self.assertEqual(transfer.prompts_info(self.target)['count'], 0)
        self.assertFalse(self.target.exists())
        first = transfer.create_prompt_template(self.target)
        original = Path(first['path']).read_bytes()
        second = transfer.create_prompt_template(self.target)
        third = transfer.create_prompt_template(self.target)
        self.assertEqual((first['key'], second['key'], third['key']),
                         ('my-prompt', 'my-prompt-2', 'my-prompt-3'))
        self.assertEqual([item['title'] for item in (first, second, third)],
                         ['我的清洗提示詞（請編輯）', '我的清洗提示詞 2（請編輯）',
                          '我的清洗提示詞 3（請編輯）'])
        profiles = load_prompt_profiles(self.target)
        self.assertEqual([profiles[item['key']]['title'] for item in (first, second, third)],
                         [item['title'] for item in (first, second, third)])
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assertEqual(transfer.prompts_info(self.target)['count'], 3)
        with self.assertRaisesRegex(ValueError, '已存在'):
            transfer._publish(Path(first['path']), b'changed')
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assertEqual(list(self.target.glob('.prompt-*')), [self.target / '.prompt-transfer.lock'])

    def test_template_content_loads_and_exports_without_warnings(self):
        created = transfer.create_prompt_template(self.target)
        content = Path(created['path']).read_text(encoding='utf-8')
        self.assertIn('my-prompt', load_prompt_profiles(self.target))
        for rule in ('[待確認：疑似 XXX]', '[內容不清，需回聽]', '20%', '不要猜測講者姓名'):
            self.assertIn(rule, content)
        for path_prefix in ('/Users/', '/home/', '~/', 'C:\\Users\\'):
            self.assertNotIn(path_prefix, content)
        preview = transfer.export_prompts(self.target, self.base / 'template.zip')
        self.assertEqual(preview['count'], 1)
        self.assertEqual(preview['warnings'], [])

    def test_prompt_directory_errors_are_friendly(self):
        blocked = self.base / 'blocked'
        blocked.write_text('範例', encoding='utf-8')
        for action in (transfer.prompts_info, transfer.create_prompt_template):
            with self.subTest(action=action.__name__):
                with self.assertRaisesRegex(ValueError, '提示詞目錄不是資料夾') as error:
                    action(blocked)
                self.assertNotIn(str(blocked), str(error.exception))
        for action in (transfer.prompts_info, transfer.create_prompt_template):
            with self.subTest(action=action.__name__):
                with patch.object(Path, 'exists', side_effect=OSError('PRIVATE_PATH')):
                    with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案') as error:
                        action(self.target)
                    self.assertNotIn('PRIVATE_PATH', str(error.exception))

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
        preview = transfer.export_prompts(self.source, destination)
        with patch('src.prompt_transfer.os.replace', side_effect=OSError('模擬寫入失敗')):
            with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案'):
                transfer.export_prompts(self.source, destination, dry_run=False, preview_token=preview['preview_token'])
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

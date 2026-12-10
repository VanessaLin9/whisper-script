import tempfile
import unittest
from pathlib import Path

from src.prompt_profiles import load_prompt_profiles


class PromptProfileTests(unittest.TestCase):
    def test_local_metadata_and_empty_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            self.assertEqual(list(load_prompt_profiles(directory)), ["builtin-proofread", "new"])
            note = directory / "example.md"
            note.write_text("---\nkey: example\ntitle: 範例提示詞\npage_id: example-page-id\n---\n\n私有內文", encoding="utf-8")
            profiles = load_prompt_profiles(directory)
            self.assertEqual(profiles["example"]["label"], "範例提示詞")
            self.assertEqual(profiles["example"]["source"], "example-page-id")
            self.assertEqual(profiles["example"]["local_path"], str(note.resolve()))
            self.assertEqual(list(profiles), ["builtin-proofread", "new", "example"])

    def test_missing_directory_only_has_new(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertEqual(list(load_prompt_profiles(Path(temp_dir) / "missing")), ["builtin-proofread", "new"])

    def test_note_without_front_matter_uses_filename(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            note = Path(temp_dir) / "legacy.md"
            note.write_text("私有內文\n" + "內容\n" * 100, encoding="utf-8")
            profile = load_prompt_profiles(Path(temp_dir))["legacy"]
            self.assertEqual((profile["label"], profile["source"]), ("legacy", "local"))

    def test_unclosed_front_matter_uses_filename(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            note = Path(temp_dir) / "unfinished.md"
            note.write_text("---\nkey: other\ntitle: 其他\n" + "內容\n" * 100, encoding="utf-8")
            profiles = load_prompt_profiles(Path(temp_dir))
            self.assertIn("unfinished", profiles)
            self.assertNotIn("other", profiles)
            self.assertEqual(profiles["unfinished"]["label"], "unfinished")


if __name__ == "__main__":
    unittest.main()

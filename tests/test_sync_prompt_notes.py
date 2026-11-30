import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.sync_prompt_notes import _api_page_id, _render_note, build_parser, main


class PromptSyncTests(unittest.TestCase):
    def test_api_page_id_accepts_prefixed_fake_id(self):
        fake = "00000000-0000-0000-0000-000000000000"
        self.assertEqual(_api_page_id("example-" + fake), fake)

    def test_rendered_note_keeps_metadata_without_page_link(self):
        rendered = _render_note(
            key="example", title="範例提示詞", page_id="example-page-id",
            page={"properties": {}}, body=["## 詞彙", "- ProjectX"],
        )
        self.assertIn("key: example", rendered)
        self.assertIn("page_id: example-page-id", rendered)
        self.assertNotIn("source:", rendered)
        self.assertIn("- ProjectX", rendered)

    def test_missing_local_registry_exits_before_network(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing.json"
            with patch("urllib.request.urlopen", side_effect=AssertionError("不應連線")):
                self.assertEqual(main(["--registry", str(missing)]), 1)

    def test_registry_is_local_and_dry_run_uses_mock(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            registry = root / "prompt_sources.json"
            registry.write_text(json.dumps({"notes": [{"key": "example", "title": "範例", "page_id": "example-page-id", "filename": "example.md"}]}))
            with patch.dict("os.environ", {"NOTION_TOKEN": "fake"}), patch("scripts.sync_prompt_notes._request_json", return_value={"properties": {}, "results": [], "has_more": False}):
                self.assertEqual(main(["--registry", str(registry), "--output-dir", str(root / "notes"), "--dry-run"]), 0)
            self.assertFalse((root / "notes").exists())

    def test_direct_page_options_bypass_registry_and_use_environment_token(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "notes"
            with patch.dict("os.environ", {"NOTION_TOKEN": "fake"}), \
                 patch("scripts.sync_prompt_notes._load_registry", side_effect=AssertionError("不應讀取清單")), \
                 patch("scripts.sync_prompt_notes._sync_one", return_value=output / "custom.md") as sync:
                self.assertEqual(main(["--page-id", "example-page-id", "--title", "範例", "--filename", "custom.md", "--output-dir", str(output), "--dry-run"]), 0)
            self.assertEqual(sync.call_args.args[0], {"key": "custom", "title": "範例", "page_id": "example-page-id", "filename": "custom.md"})
            self.assertEqual(sync.call_args.kwargs["token"], "fake")

    def test_token_command_line_option_is_unavailable(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["--token", "fake"])


if __name__ == "__main__":
    unittest.main()

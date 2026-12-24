import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.postprocessing.preparer import prepare_file, prepare_transcript


class TranscriptPreparerTests(unittest.TestCase):
    def test_txt_and_manifest_writes_request_lf_newlines(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "raw.txt"
            source.write_bytes("第一段\n第二段\n".encode("utf-8"))
            output = Path(tmp) / "prepared.txt"
            original = Path.write_text
            calls = []
            def record(path, data, *args, **kwargs):
                calls.append((path, kwargs.get("newline")))
                return original(path, data, *args, **kwargs)
            with patch.object(Path, "write_text", record):
                prepared, manifest, _ = prepare_file(source, output)
            self.assertEqual(calls, [(prepared, "\n"), (manifest, "\n")])
            self.assertNotIn(b"\r\n", prepared.read_bytes())
            self.assertNotIn(b"\r\n", manifest.read_bytes())

    def test_preserves_fragment_text_and_removes_only_adjacent_duplicates(self):
        source = "  第一段  \n第一段\n第二段\n第一段\n\n"

        prepared, stats = prepare_transcript(source, paragraph_chars=40)

        self.assertEqual(prepared, "第一段，第二段，第一段\n")
        self.assertEqual(stats.input_fragments, 4)
        self.assertEqual(stats.output_fragments, 3)
        self.assertEqual(stats.adjacent_duplicates_removed, 1)

    def test_rejects_semantically_risky_small_paragraph_limit(self):
        with self.assertRaises(ValueError):
            prepare_transcript("內容", paragraph_chars=39)

    def test_file_output_is_fail_closed_and_manifest_is_auditable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "meeting.txt"
            output = root / "meeting_prepared.txt"
            source.write_text("Alpha\nAlpha\nBeta\n", encoding="utf-8")

            prepared, manifest, stats = prepare_file(source, output)

            self.assertEqual(prepared.read_text(encoding="utf-8"), "Alpha Beta\n")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(payload["stats"]["adjacent_duplicates_removed"], 1)
            self.assertEqual(payload["source"], str(source.resolve()))
            self.assertEqual(payload["packing"], "latin")
            self.assertIn("pack fragments into bounded paragraphs with spaces", payload["transformations"])
            self.assertNotIn("Chinese commas", " ".join(payload["transformations"]))
            self.assertEqual(stats.output_fragments, 2)
            with self.assertRaises(FileExistsError):
                prepare_file(source, output)

    def test_never_allows_source_overwrite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "meeting.txt"
            source.write_text("內容\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                prepare_file(source, source, force=True)

    def test_english_preclean_joins_with_spaces_and_keeps_sentence_punctuation(self):
        source = (
            "Welcome everyone.\n"
            "Today we will review the roadmap\n"
            "and the remaining risks?\n"
            "Please keep the original commas, too.\n"
        )
        prepared, stats = prepare_transcript(source, paragraph_chars=240, language="en")
        self.assertNotIn("，", prepared)
        self.assertEqual(
            prepared,
            "Welcome everyone. Today we will review the roadmap and the remaining risks? Please keep the original commas, too.\n",
        )
        self.assertEqual(stats.output_fragments, 4)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = root / "english.txt"
            output = root / "english_prepared.txt"
            raw.write_text(source, encoding="utf-8")
            prepared_path, manifest, _ = prepare_file(raw, output, language="en")
            text = prepared_path.read_text(encoding="utf-8")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertNotIn("，", text)
            self.assertEqual(payload["packing"], "latin")
            self.assertEqual(payload["language"], "en")
            self.assertIn("pack fragments into bounded paragraphs with spaces", payload["transformations"])
            self.assertNotIn("Chinese commas", json.dumps(payload, ensure_ascii=False))

    def test_chinese_preclean_keeps_chinese_comma_packing(self):
        source = "今天先確認範圍\n接著討論時程\n最後列出待辦\n"
        prepared, _ = prepare_transcript(source, paragraph_chars=40, language="zh")
        self.assertEqual(prepared, "今天先確認範圍，接著討論時程，最後列出待辦\n")

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = root / "chinese.txt"
            output = root / "chinese_prepared.txt"
            raw.write_text(source, encoding="utf-8")
            prepared_path, manifest, _ = prepare_file(raw, output, language="zh")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(prepared_path.read_text(encoding="utf-8"), "今天先確認範圍，接著討論時程，最後列出待辦\n")
            self.assertEqual(payload["packing"], "cjk")
            self.assertIn("pack fragments into bounded paragraphs with Chinese commas", payload["transformations"])

    def test_mixed_chinese_english_preclean_keeps_chinese_commas(self):
        source = "我們先看 API\n然後檢查 dashboard\n最後更新 ticket\n"
        prepared, _ = prepare_transcript(source, paragraph_chars=80, language="auto")
        self.assertEqual(prepared, "我們先看 API，然後檢查 dashboard，最後更新 ticket\n")
        self.assertIn("，", prepared)

    def test_non_cjk_text_without_language_uses_spaces(self):
        prepared, _ = prepare_transcript("Hello team\nLet's start\n", paragraph_chars=80)
        self.assertEqual(prepared, "Hello team Let's start\n")
        self.assertNotIn("，", prepared)


if __name__ == "__main__":
    unittest.main()

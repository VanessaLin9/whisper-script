import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.migrate_prompt_sources import migrate


class MigrationTests(unittest.TestCase):
    def test_adds_front_matter_to_legacy_note_without_changing_body(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "config").mkdir()
            source = repo / "config" / "prompt_sources.json"
            source.write_text(json.dumps({"notes": [{"key": "example", "title": "範例", "filename": "legacy.md"}]}), encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "config/prompt_sources.json"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "測試"], check=True)
            config = root / "private-config"
            notes = root / "private-data" / "prompt_notes"
            notes.mkdir(parents=True)
            note = notes / "legacy.md"
            body = b"\xef\xbb\xbf\xe5\x8e\x9f\xe5\xa7\x8b\xe5\x85\xa7\xe6\x96\x87\r\n\x00tail"
            note.write_bytes(body)
            digest = hashlib.sha256(body).hexdigest()

            first = migrate(repo, "HEAD", config, notes)
            self.assertEqual((first["created"], first["updated"]), (1, 1))
            self.assertEqual((Path(first["backup"]) / "legacy.md").read_bytes(), body)
            prefix = "---\nkey: example\ntitle: 範例\n---\n".encode("utf-8")
            self.assertTrue(note.read_bytes().startswith(prefix))
            self.assertEqual(hashlib.sha256(note.read_bytes()[len(prefix):]).hexdigest(), digest)
            after_first = note.read_bytes()
            second = migrate(repo, "HEAD", config, notes)
            self.assertEqual((second["created"], second["updated"]), (0, 0))
            self.assertEqual(note.read_bytes(), after_first)

    def test_backup_idempotence_and_body_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "config").mkdir()
            source = repo / "config" / "prompt_sources.json"
            source.write_text(json.dumps({"notes": [{"key": "example", "title": "範例", "page_id": "example-page-id", "filename": "example.md"}]}), encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "config/prompt_sources.json"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "測試"], check=True)
            config = root / "private-config"
            notes = root / "private-data" / "prompt_notes"
            notes.mkdir(parents=True)
            body = b"\n\xe6\xb8\xac\xe8\xa9\xa6\xe5\x85\xa7\xe6\x96\x87\n"
            note = notes / "example.md"
            note.write_bytes(b"---\npage_id: example-page-id\n---\n" + body)
            digest = hashlib.sha256(body).hexdigest()
            first = migrate(repo, "HEAD", config, notes)
            self.assertEqual((first["created"], first["updated"]), (1, 1))
            self.assertTrue((Path(first["backup"]) / "example.md").exists())
            self.assertEqual(hashlib.sha256(note.read_bytes().split(b"---\n", 2)[-1]).hexdigest(), digest)
            original = (config / "prompt_sources.json").read_bytes()
            second = migrate(repo, "HEAD", config, notes)
            self.assertEqual((second["created"], second["updated"]), (0, 0))
            self.assertEqual((config / "prompt_sources.json").read_bytes(), original)
            self.assertTrue(Path(second["backup"]).exists())


if __name__ == "__main__":
    unittest.main()

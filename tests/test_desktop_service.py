"""Desktop lifecycle tests: real files + fake local transcription binaries."""
import json
import errno
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.common.cancellation import CancellationController, OperationCancelled
from src.desktop.service import ACTION_REGISTRY, HANDLERS, DesktopService, DuplicateImportError, atomic_json, digest, dispatch, local_timestamp, meeting_lock, public_error, read_json
from src.desktop.jobs import contract_digest
from src.output_manager import SourceKind
from src.output_manager.types import WorkspaceError, WorkspaceStage
from src.platform_support import find_executable as real_find_executable
from src.agent_connection import mark_mcp_seen
from src.agent_connection import connection_info
from src.transcription import Stage, TranscriptionError
from src.web_ui.__main__ import _configure_packaged_log

REPO = Path(__file__).resolve().parents[1]


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.data_env = patch.dict(os.environ, {
            "WHISPER_SCRIPT_CONFIG_DIR": str(self.home / "config"),
            "WHISPER_SCRIPT_DATA_DIR": str(self.home / "data"),
        })
        self.data_env.start()
        self.addCleanup(self.data_env.stop)
        self.root = self.home / "meetings"
        self.whisper = self.home / "other"
        (self.whisper / "models").mkdir(parents=True)
        (self.whisper / "models/ggml-medium.bin").write_bytes(b"model")
        (self.whisper / "models/ggml-small.bin").write_bytes(b"model")
        (self.whisper / "build/bin").mkdir(parents=True)
        settings = {"output_root": str(self.root), "whisper_root": str(self.whisper)}
        if os.name == "nt":
            fake_dir = self.home / "fake_bin"
            fake_dir.mkdir()
            for name in ("ffmpeg", "ffprobe", "whisper-cli"):
                wrapper = fake_dir / f"{name}.cmd"
                wrapper.write_text(f'@"{sys.executable}" "{REPO / "tests/fake_bin/fake_tool.py"}" {name} %*\n', encoding="utf-8")
                settings[name.replace("-", "_")] = str(wrapper)
        else:
            (self.whisper / "build/bin/whisper-cli").symlink_to(REPO / "tests/fake_bin/whisper-cli")
        self.service = DesktopService(self.repo, settings)
        self.audio = self.home / "Voice Memo.m4a"
        self.audio.write_bytes(b"original audio")
        self.env = patch.dict(os.environ, {"PATH": str(REPO / "tests/fake_bin") + os.pathsep + os.environ["PATH"]})
        self.env.start()
        self.addCleanup(self.env.stop)
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "meeting-summary-spec.md").write_text("# 會議記錄規格\ncoverage rules\n", encoding="utf-8")
        self.notes = self.home / "notes"
        self.notes.mkdir()
        (self.notes / "test.md").write_text("---\nkey: test\ntitle: 測試提示詞\n---\nprivate vocabulary", encoding="utf-8")
        (self.notes / "other.md").write_text("---\nkey: other\ntitle: 其他提示詞\n---\nother vocabulary", encoding="utf-8")
        self.profiles = patch.dict(os.environ, {"PROMPT_NOTES_DIR": str(self.notes)})
        self.profiles.start()
        self.addCleanup(self.profiles.stop)

    def add(self):
        result = self.service.import_audio(str(self.audio), "中文 AI 會議", "2026-09-07 09:30")
        return Path(result["meeting"]["id"])

    def test_agent_connection_config_and_recent_call(self):
        result = dispatch(self.service, {"action": "agent_connection"})
        config = json.loads(result["config_json"])["mcpServers"]["meeting-desk"]
        self.assertEqual(config["cwd"], str(self.repo.resolve()))
        self.assertEqual(config["args"], ["-m", "src.mcp_server"])
        self.assertIn(result["status"], ("尚未接上", "可以接上"))
        self.assertTrue(result["first_run"])
        self.assertNotIn("token", result["config_json"].lower())
        mark_mcp_seen(self.repo)
        connected = self.service.agent_connection()
        self.assertEqual(connected["status"], "已接上")
        self.assertIsNotNone(connected["last_seen"])
        self.assertEqual(set(json.loads((self.home / "config/mcp-last-seen.json").read_text())), {"at"})

    def test_recent_mcp_call_stays_connected_when_local_python_lacks_package(self):
        mark_mcp_seen(self.repo)
        with patch("src.agent_connection.subprocess.run", return_value=SimpleNamespace(returncode=2)):
            result = connection_info(self.repo)
        self.assertEqual(result["status"], "已接上")
        self.assertFalse(result["server_ok"])
        self.assertFalse(result["dependency_installed"])

    def test_connection_check_uses_repo_venv_when_available(self):
        venv = self.repo / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        venv.parent.mkdir(parents=True)
        venv.write_bytes(b"synthetic interpreter")
        with patch("src.agent_connection.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            result = connection_info(self.repo)
        self.assertEqual(run.call_args.args[0][0], str(venv.resolve()))
        self.assertEqual(result["status"], "可以接上")
        self.assertTrue(result["server_ok"])

    def test_prepared_meeting_guides_to_agent_setup_until_seen(self):
        folder = self.add()
        paths = self.service.paths(folder)
        paths["raw"].write_text("test", encoding="utf-8")
        paths["prepared"].write_text("test", encoding="utf-8")
        self.assertIn("接上 AI 助理", self.service.row(folder)["next_step"])
        mark_mcp_seen(self.repo)
        self.assertEqual(self.service.row(folder)["next_step"], "")

    def test_packaged_agent_config_uses_executable_entry(self):
        executable = self.home / "app" / "Meeting Desk Web.exe"
        executable.parent.mkdir()
        executable.write_bytes(b"binary")
        with patch("src.agent_connection.is_frozen", return_value=True), \
             patch("src.agent_connection.sys.executable", str(executable)), \
             patch("src.agent_connection.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            result = connection_info(self.repo)
        config = json.loads(result["config_json"])["mcpServers"]["meeting-desk"]
        self.assertEqual(config, {"command": str(executable.resolve()), "args": ["--mcp-server"],
                                  "cwd": str(executable.parent.resolve())})
        self.assertEqual(run.call_args.args[0], [str(executable.resolve()), "--check-mcp"])
        self.assertTrue(result["server_ok"])
        self.assertEqual(result["status"], "可以接上")
        self.assertEqual(result["install_command"], "")

    def test_builtin_handoff_without_custom_notes_and_optional_mcp_profile(self):
        for note in self.notes.glob("*.md"):
            note.unlink()
        folder = self.add()
        self.service.process(str(folder))
        profiles = self.service.environment()["profiles"]
        self.assertEqual([item["key"] for item in profiles], ["builtin-proofread"])
        result = dispatch(self.service, {"action": "handoff", "folder": str(folder)})
        self.assertTrue(result["builtin_default"])
        self.assertTrue(result["meeting"]["clean_handoff"])
        self.assertEqual(result["profile"], "builtin-proofread")
        instruction = result["agent_instruction"]
        self.assertIn("Meeting Desk MCP", instruction)
        self.assertIn("中文 AI 會議", instruction)
        self.assertIn(result["job_id"], instruction)
        self.assertIn(result["path"], instruction)
        self.assertNotIn("original audio", instruction)
        self.assertNotIn(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), instruction)
        job = read_json(Path(result["path"]))
        self.assertEqual(job["profile"]["key"], "builtin-proofread")
        self.assertTrue(Path(job["profile"]["path"]).is_file())

    def test_builtin_clean_job_import_and_review_finishes_without_notes(self):
        for note in self.notes.glob("*.md"):
            note.unlink()
        folder = self.prepared()
        packet = self.service.handoff(str(folder))
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.write_outbox(packet, body)
        self.service.import_job(str(folder))
        result = self.service.review(str(folder))
        self.assertTrue(result["meeting"]["reviewed"])
        self.assertFalse(result["notes_job_skipped"])
        self.assertFalse(result["notes_job_error"])
        self.assertIn("會議記錄工作已建立", result["next_step"])
        self.assertFalse(read_json(folder / "desktop_state.json").get("error"))
        self.assertTrue(read_json(folder / "desktop_state.json").get("handoffs", {}).get("notes"))

    def test_legacy_reviewed_builtin_error_is_hidden_without_rewriting_state(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "builtin-proofread")
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.write_outbox(packet, body)
        self.service.import_job(str(folder))
        self.service.review(str(folder))
        state_path = folder / "desktop_state.json"
        state = read_json(state_path)
        legacy_error = ("內容已確認，但自動建立會議記錄工作失敗："
                        "找不到建立會議記錄工作所需的提示詞 profile；請先建立清洗工作。")
        state["error"] = legacy_error
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        before = state_path.read_bytes()

        for meeting in (self.service.row(folder), dispatch(self.service, {"action": "list"})["meetings"][0]):
            self.assertTrue(meeting["reviewed"])
            self.assertEqual(meeting["error"], "")
            self.assertIn("會議記錄工作已建立", meeting["next_step"])
        self.assertEqual(state_path.read_bytes(), before)

        state["profile"] = ""
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.service.row(folder)["error"], "")
        state["profile"] = "test"
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.service.row(folder)["error"], legacy_error)

    def test_successful_handoff_and_cleaned_import_clear_prior_error(self):
        folder = self.prepared()
        state_path = folder / "desktop_state.json"
        state = read_json(state_path)
        state["error"] = "舊階段錯誤"
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        packet = self.service.handoff(str(folder), "builtin-proofread")
        self.assertEqual(packet["meeting"]["error"], "")
        self.assertEqual(read_json(state_path)["error"], "")

        state = read_json(state_path)
        state["error"] = "舊階段錯誤"
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.write_outbox(packet, body)
        self.assertEqual(self.service.import_job(str(folder))["meeting"]["error"], "")
        self.assertEqual(read_json(state_path)["error"], "")

    def test_clean_handoff_keeps_active_process_failure(self):
        folder = self.prepared()
        state_path = folder / "desktop_state.json"
        state = read_json(state_path)
        state.update(status="failed", error="轉錄處理失敗")
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        result = self.service.handoff(str(folder), "builtin-proofread")
        self.assertEqual(result["meeting"]["error"], "轉錄處理失敗")

    def test_manual_cleaned_without_handoff_can_be_checked_and_reviewed(self):
        for note in self.notes.glob("*.md"):
            note.unlink()
        folder = self.prepared()
        cleaned = self.service.paths(folder)["cleaned"]
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        first = self.service.import_cleaned(str(folder), str(cleaned))
        self.assertFalse(first["meeting"]["reviewed"])
        self.service.import_cleaned(str(folder), str(cleaned))
        state = read_json(folder / "desktop_state.json")
        self.assertEqual(state["cleaned_source"], "manual")
        self.assertEqual(state["quality"]["status"], "pending_review")
        self.assertTrue(self.service.review(str(folder))["meeting"]["reviewed"])

    def test_manual_cleaned_still_checks_blank_and_short_content(self):
        folder = self.prepared()
        cleaned = self.service.paths(folder)["cleaned"]
        for text, message in (("   ", "空白"), ("短", "20%")):
            cleaned.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, message):
                self.service.import_cleaned(str(folder), str(cleaned))
        self.assertFalse(read_json(folder / "desktop_state.json").get("cleaned_source"))

    def test_manual_cleaned_does_not_guess_an_available_notes_profile(self):
        folder = self.prepared()
        source = self.home / "clean.txt"
        source.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        result = self.service.review(str(folder))
        self.assertFalse(result["notes_job_skipped"])
        self.assertFalse(result["notes_job_error"])
        self.assertTrue(result["meeting"]["reviewed"])
        self.assertTrue(read_json(folder / "desktop_state.json").get("handoffs", {}).get("notes"))
        self.assertTrue(self.service.handoff(str(folder), "test", summary=True)["job_id"])

    def test_builtin_clean_can_create_notes_without_background(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "builtin-proofread")
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.write_outbox(packet, body)
        self.service.import_job(str(folder))
        result = self.service.review(str(folder))
        self.assertFalse(result["notes_job_skipped"])
        job = read_json(Path(result["notes_job"]["path"]))
        self.assertIsNone(job["profile"])
        self.assertEqual(job["notes_format"]["key"], "auto")
        self.assertIn("會議記錄格式", result["notes_job"]["agent_instruction"])
        self.assertTrue(self.service.handoff(str(folder), "builtin-proofread", summary=True)["deduplicated"])
        coverage = Path(job["expected_output"]["coverage_path"])
        draft = Path(job["expected_output"]["draft_path"])
        coverage.parent.mkdir(parents=True, exist_ok=True)
        coverage.write_text(json.dumps({"topics": [{
            "topic": "示範議題", "source_span": "開頭", "classification": "progress",
            "evidence": body, "owner_evidence": "", "included_in": "進度", "uncertainty": "",
        }]}), encoding="utf-8")
        draft.write_text("# 會議記錄\n示範議題。\n", encoding="utf-8")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(coverage), "sha256": digest(coverage)},
            "draft": {"path": str(draft), "sha256": digest(draft)},
        }), encoding="utf-8")
        self.assertTrue(Path(self.service.import_notes(str(folder))["draft_path"]).is_file())

    def test_legacy_state_profile_still_supplies_notes_background(self):
        folder = self.prepared()
        source = self.home / "clean.txt"
        source.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        path = folder / "desktop_state.json"
        state = read_json(path)
        state["profile"] = "test"
        state.pop("notes_profile", None)
        path.write_text(json.dumps(state), encoding="utf-8")
        job = read_json(Path(self.service.review(str(folder))["notes_job"]["path"]))
        self.assertEqual(job["profile"]["key"], "test")

    def test_notes_formats_and_custom_path_safety(self):
        formats = dispatch(self.service, {"action": "list_notes_formats"})["formats"]
        self.assertEqual([item["key"] for item in formats[:5]],
                         ["auto", "standup", "decision", "interview", "one-on-one"])
        self.assertTrue(all(item["built_in"] and Path(item["path"]).is_file() for item in formats[:5]))
        saved = dispatch(self.service, {"action": "save_notes_format", "key": "team-sync",
                                        "label": "示範格式", "description": "## 待辦\n只記明確事項。"})["format"]
        self.assertFalse(saved["built_in"])
        self.assertTrue(Path(saved["path"]).is_file())
        updated = self.service.save_notes_format("team-sync", "新名稱", "## 決議\n不可編造。")["format"]
        self.assertNotEqual(updated["sha256"], saved["sha256"])
        for key in ("../escape", "auto", "team/sync", "CON", "has space"):
            normalized = self.service.save_notes_format(key, "名稱", "內容", mode="create")["format"]
            self.assertFalse(normalized["built_in"])
            self.assertNotEqual(normalized["key"], "auto")
        with self.assertRaises(ValueError):
            self.service.delete_notes_format("auto")
        self.assertTrue(self.service.delete_notes_format("team-sync")["deleted"])
        self.assertFalse(Path(saved["path"]).exists())

    def test_notes_format_suggestions_and_safe_save(self):
        suggest = self.service.suggest_notes_format("auto")
        self.assertEqual(suggest["name"], "我的格式")
        self.assertEqual(suggest["key"], "format-1")
        self.assertIn("## 待辦", suggest["description"])
        self.assertIn("不可編造", suggest["description"])
        first = self.service.save_notes_format("", suggest["name"], suggest["description"], mode="create")["format"]
        self.assertEqual(first["key"], "format-1")
        self.assertEqual(self.service.suggest_notes_format("standup")["name"], "我的格式 2")
        standup = self.service.suggest_notes_format("standup")
        self.assertIn("## 已完成與進度", standup["description"])
        self.assertFalse(standup["description"].startswith("# "))
        decision = self.service.suggest_notes_format("decision")
        self.assertIn("## 討論與選項", decision["description"])
        self.assertFalse(decision["description"].startswith("# "))
        self.assertEqual(standup["key"], "format-2")
        self.assertEqual(self.service.normalize_notes_format_key("Team Sync!")["key"], "team-sync")
        self.assertEqual(self.service.normalize_notes_format_key("中文名稱")["key"], "format-2")
        self.assertEqual(self.service.normalize_notes_format_key("我的格式 2")["key"], "format-2")
        self.assertLessEqual(len(self.service.normalize_notes_format_key("1" * 80)["key"]), 64)
        second = self.service.save_notes_format("auto", "Other", "Second", mode="create")["format"]
        self.assertNotEqual(second["key"], "auto")
        duplicate = self.service.save_notes_format(first["key"], "Third", "Third", mode="create")["format"]
        self.assertEqual(duplicate["key"], "format-2")
        self.assertEqual(self.service.normalize_notes_format_key("我的格式 3")["key"], "format-3")
        self.assertEqual(self.service.normalize_notes_format_key("Team Sync!")["key"], "team-sync")
        self.service.save_notes_format("team-sync", "Team Sync", "Notes", mode="create")
        self.assertEqual(self.service.normalize_notes_format_key("Team Sync!")["key"], "team-sync-2")
        self.assertEqual(self.service.save_notes_format("team-sync", "Again", "Notes", mode="create")["format"]["key"], "team-sync-2")
        self.assertIn("我的格式", Path(first["path"]).read_text(encoding="utf-8"))
        edit_draft = self.service.suggest_notes_format(mode="update", edit_key=first["key"])
        self.assertEqual(edit_draft["name"], "我的格式")
        self.assertEqual(edit_draft["key"], first["key"])
        self.assertEqual(edit_draft["description"], first["description"])
        self.assertEqual(self.service.suggest_notes_format(first["key"])["description"], first["description"])
        custom = self.service.save_notes_format("custom-agenda", "自訂議程", "## 自訂段落\n整理有證據的內容。", mode="create")["format"]
        custom_draft = self.service.suggest_notes_format(custom["key"])
        self.assertIn("## 自訂段落", custom_draft["description"])
        self.assertFalse(custom_draft["description"].startswith("# "))
        self.assertEqual(custom_draft["description"], "## 自訂段落\n整理有證據的內容。")
        name_only = self.service.save_notes_format(edit_draft["key"], "新格式名稱", edit_draft["description"],
                                                   mode="update", original_key=first["key"])["format"]
        self.assertEqual(name_only["key"], first["key"])
        self.assertEqual(self.service.save_notes_format("", "再改名稱", "Notes", mode="update",
                                                       original_key=first["key"])["format"]["key"], first["key"])
        conflict = self.service.save_notes_format(second["key"], "Conflict", "Safe", mode="update",
                                                   original_key=duplicate["key"])["format"]
        self.assertNotEqual(conflict["key"], second["key"])
        self.assertIn("Second", Path(second["path"]).read_text(encoding="utf-8"))
        renamed = self.service.save_notes_format("New Name!", "Renamed", "Changed", mode="update",
                                                 original_key=first["key"])["format"]
        self.assertEqual(renamed["key"], "new-name")
        self.assertFalse(Path(first["path"]).exists())
        self.assertIn("new-name", [item["key"] for item in self.service.list_notes_formats()["formats"]])

    def test_format_selection_stales_queued_notes_and_rebuilds(self):
        folder = self.prepared()
        source = self.home / "clean.txt"
        source.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        first = self.service.review(str(folder))["notes_job"]
        self.assertEqual(read_json(Path(first["path"]))["notes_format"]["key"], "auto")
        self.service.select_notes_options(str(folder), "standup")
        rows = self.service.list_jobs(stage="notes")["jobs"]
        self.assertIn("notes_format", rows[0]["stale_reasons"])
        second = self.service.handoff(str(folder), "", summary=True, notes_format="standup")
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertEqual(read_json(Path(second["path"]))["notes_format"]["key"], "standup")
        self.assertEqual(read_json(folder / "desktop_state.json")["notes_format"], "standup")
        self.assertEqual(read_json(self.root / ".llm_jobs" / "archive" / Path(first["path"]).name)["status"], "stale")

    def test_builtin_remains_selectable_with_custom_profiles(self):
        folder = self.add()
        self.service.process(str(folder))
        keys = [item["key"] for item in self.service.environment()["profiles"]]
        self.assertIn("builtin-proofread", keys)
        self.assertIn("test", keys)
        custom = self.service.handoff(str(folder), "test")
        self.assertFalse(custom["builtin_default"])
        self.assertEqual(custom["profile"], "test")
        builtin = self.service.handoff(str(folder), "builtin-proofread")
        self.assertTrue(builtin["builtin_default"])

    def test_transcription_warning_persists_in_meeting_status(self):
        folder = self.add()
        warning = {"code": "repetition", "start_line": 128, "start_ms": 433000,
                   "repeat_lines": 158, "total_lines": 285, "estimated_loss_ratio": .386,
                   "message": "逐字稿從 07:13 之後連續重複同一句。"}

        def fake_transcribe(request, **kwargs):
            base = folder / f"{request.stem}_transcription"
            Path(f"{base}.txt").write_text("假逐字稿\n", encoding="utf-8")
            Path(f"{base}.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n假逐字稿\n", encoding="utf-8")
            return SimpleNamespace(warnings=(warning,), backend="CPU")

        with patch("src.desktop.service.transcribe", side_effect=fake_transcribe):
            result = self.service.process(str(folder))
        paths = self.service.paths(folder)
        self.assertTrue(result["meeting"]["prepared"])
        self.assertEqual(result["files"]["raw"], str(paths["raw"]))
        self.assertEqual(result["files"]["srt"], str(paths["srt"]))
        self.assertEqual(result["meeting"]["warnings"], [warning])
        self.assertIn("轉錄警告", result["meeting"]["status"])
        self.assertEqual(dispatch(self.service, {"action": "list"})["meetings"][0]["warnings"], [warning])

    def test_help_registry_matches_dispatch_actions(self):
        help_result = dispatch(self.service, {"action": "help"})
        listed = [item["name"] for item in help_result["actions"]]
        self.assertEqual(listed, [item["name"] for item in ACTION_REGISTRY])
        self.assertEqual(set(listed), {"help", "environment", "agent_connection", "settings", "settings_root_changed", "list", "list_jobs", "inspect",
                                       "import", "process", "retranscribe_warning", "retranscribe", "delete_meeting", "handoff", "import_cleaned", "import_job",
                                       "import_notes", "review", "preview", "rename", "save_edit", "select_raw", "prompts_info",
                                       "export_prompts", "import_prompts", "create_prompt_template", "open_prompts_dir", "list_notes_formats", "suggest_notes_format", "normalize_notes_format_key", "save_notes_format", "delete_notes_format", "select_notes_options"})

    def test_prompt_actions_and_immediate_profile_reload(self):
        info = dispatch(self.service, {"action": "prompts_info"})
        self.assertEqual(info["count"], 2)
        self.assertTrue(os.path.samefile(info["path"], self.notes))
        created = dispatch(self.service, {"action": "create_prompt_template"})
        profiles = dispatch(self.service, {"action": "environment"})["profiles"]
        self.assertIn(created["key"], [p["key"] for p in profiles])
        with patch("src.desktop.service.open_directory") as opener:
            dispatch(self.service, {"action": "open_prompts_dir"})
        opener.assert_called_once_with(self.notes.resolve())
        destination = self.home / "prompts.zip"
        export_preview = dispatch(self.service, {"action": "export_prompts", "destination": str(destination)})
        self.assertFalse(destination.exists())
        exported = dispatch(self.service, {"action": "export_prompts", "destination": str(destination),
                                           "dry_run": False, "preview_token": export_preview["preview_token"]})
        self.assertEqual(exported["count"], 3)
        preview = dispatch(self.service, {"action": "import_prompts", "source": str(destination), "on_conflict": "rename"})
        result = dispatch(self.service, {"action": "import_prompts", "source": str(destination), "on_conflict": "rename",
                                         "dry_run": False, "preview_token": preview["preview_token"]})
        self.assertEqual(len(result["imported"]), 3)
        self.assertEqual(len(self.service.environment()["profiles"]), 7)
        for action, field in (("export_prompts", "destination"), ("import_prompts", "source")):
            with self.assertRaisesRegex(ValueError, "絕對路徑"):
                dispatch(self.service, {"action": action, field: "relative"})

    def test_open_prompts_dir_reports_friendly_errors(self):
        blocked = self.home / 'prompt-path-file'
        blocked.write_text('範例', encoding='utf-8')
        with patch('src.desktop.service.default_prompt_notes_dir', return_value=blocked):
            for action in ('prompts_info', 'create_prompt_template', 'open_prompts_dir'):
                with self.subTest(action=action):
                    with self.assertRaisesRegex(ValueError, '提示詞目錄不是資料夾') as error:
                        dispatch(self.service, {'action': action})
                    self.assertNotIn(str(blocked), str(error.exception))
        with patch('src.desktop.service.open_directory', side_effect=OSError('PRIVATE_PATH')):
            with self.assertRaisesRegex(ValueError, '無法讀寫提示詞檔案') as error:
                dispatch(self.service, {'action': 'open_prompts_dir'})
            self.assertNotIn('PRIVATE_PATH', str(error.exception))

    def test_help_can_return_one_action(self):
        result = dispatch(self.service, {"action": "help", "name": "list_jobs"})
        self.assertEqual(result["name"], "list_jobs")
        self.assertTrue(result["read_only"])
        self.assertIn("include_archive", result["optional"])
        self.assertNotIn("actions", result)

    def test_action_registry_and_handlers_are_in_sync(self):
        registered = {item["handler"] for item in ACTION_REGISTRY if item["handler"] != "help"}
        self.assertEqual(registered, set(HANDLERS))
        self.assertTrue(all(callable(handler) for handler in HANDLERS.values()))

    def test_action_registry_entries_have_consistent_schema(self):
        required_keys = {"name", "summary", "required", "optional", "returns", "read_only",
                         "long_running", "cancellable", "handler"}
        boolean_keys = {"read_only", "long_running", "cancellable"}
        for action in ACTION_REGISTRY:
            self.assertEqual(set(action), required_keys, action["name"])
            self.assertIsInstance(action["required"], dict, action["name"])
            self.assertIsInstance(action["optional"], dict, action["name"])
            self.assertIsInstance(action["returns"], list, action["name"])
            self.assertTrue(all(isinstance(value, str) for value in action["returns"]), action["name"])
            for key in boolean_keys:
                self.assertIsInstance(action[key], bool, f'{action["name"]}.{key}')

    def test_dispatch_errors_name_unknown_action(self):
        with self.assertRaisesRegex(ValueError, "未知操作.*environment.*save_edit"):
            dispatch(self.service, {"action": "not_real"})

    def test_dispatch_errors_name_missing_parameters(self):
        with self.assertRaisesRegex(ValueError, "缺少必要參數：folder"):
            dispatch(self.service, {"action": "handoff"})

    def prepared(self):
        folder = self.add()
        self.service.process(str(folder))
        return folder

    def test_empty_prompt_directory_uses_builtin_handoff(self):
        empty = self.home / "empty-notes"
        empty.mkdir()
        with patch.dict(os.environ, {"PROMPT_NOTES_DIR": str(empty)}):
            self.assertEqual([item["key"] for item in self.service.environment()["profiles"]], ["builtin-proofread"])
            folder = self.add()
            self.service.process(str(folder))
            self.assertTrue(self.service.preview(str(folder), "prepared")["text"])
            self.assertTrue(self.service.handoff(str(folder), "")["builtin_default"])

    def test_recommended_default_and_settings_persist(self):
        self.assertEqual(self.service.settings["model"], self.service.environment()["recommended_model"])
        self.assertEqual(self.service.settings["language"], "auto")
        self.service.save_settings(self.service.settings)
        self.assertEqual(self.service.settings["settings_version"], 2)
        self.assertEqual(DesktopService(self.repo).settings, self.service.settings)
        self.service.save_settings({**self.service.settings, "language": "zh"})
        self.assertEqual(DesktopService(self.repo).settings["language"], "zh")
        self.service.save_settings({**self.service.settings, "language": "en"})
        self.assertEqual(DesktopService(self.repo).settings["language"], "en")
        with self.assertRaisesRegex(ValueError, "轉錄語言"):
            self.service.save_settings({**self.service.settings, "language": "invalid"})
        self.assertTrue(all(row["ok"] for row in self.service.environment()["checks"]))
        with self.assertRaises(ValueError):
            self.service.save_settings({**self.service.settings, "model": "medium.en"})

    def test_legacy_chinese_setting_migrates_only_without_version(self):
        path = self.service.settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        paths = {"output_root": str(self.root), "whisper_root": str(self.whisper)}
        path.write_text(json.dumps({**paths, "language": "zh"}), encoding="utf-8")
        old = DesktopService(self.repo)
        self.assertEqual(old.settings["language"], "auto")
        old.save_settings({**old.settings, "output_root": str(self.root), "whisper_root": str(self.whisper)})
        self.assertEqual(read_json(path)["settings_version"], 2)
        path.write_text(json.dumps({**paths, "language": "zh", "settings_version": 2}), encoding="utf-8")
        self.assertEqual(DesktopService(self.repo).settings["language"], "zh")

    def test_process_passes_auto_and_reports_detected_language(self):
        folder = self.add()
        seen = []
        def fake_transcribe(request, **kwargs):
            seen.append(request.language)
            base = folder / f"{request.stem}_transcription"
            Path(f"{base}.txt").write_text("synthetic text", encoding="utf-8")
            Path(f"{base}.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nsynthetic text\n", encoding="utf-8")
            Path(f"{base}.json").write_text('{"result":{"language":"en"}}', encoding="utf-8")
            return SimpleNamespace(warnings=(), backend="CPU")
        with patch("src.desktop.service.transcribe", side_effect=fake_transcribe):
            result = self.service.process(str(folder))
        self.assertEqual(seen, ["auto"])
        self.assertEqual(result["language"], "en")
        self.assertEqual(read_json(folder / "desktop_state.json")["attempts"][-1]["language"], "auto")

    def test_process_reports_configured_language_when_json_omits_it(self):
        folder = self.add()
        result = self.service.process(str(folder))
        self.assertEqual(result["language"], "auto")

    def test_retranscribe_backs_up_edits_and_cleaned_then_uses_current_model(self):
        folder = self.add()
        self.service.process(str(folder))
        paths = self.service.paths(folder)
        old_raw = paths["raw"].read_bytes()
        paths["cleaned"].write_text("short cleaned", encoding="utf-8")
        revisions = folder / "manual_revisions"
        revisions.mkdir()
        (revisions / "edit.txt").write_text("short correction", encoding="utf-8")
        state = read_json(folder / "desktop_state.json")
        state["edits"] = {"raw": {"path": str(revisions / "edit.txt")}}
        inbox = self.root / '.llm_jobs' / 'inbox'
        inbox.mkdir(parents=True)
        job = inbox / 'old-job.json'
        job.write_text(json.dumps({'status': 'queued'}), encoding='utf-8')
        state['handoffs'] = {'clean': {'status': 'queued', 'job_path': str(job)}}
        (folder / "desktop_state.json").write_text(json.dumps(state), encoding="utf-8")
        warning = self.service.retranscribe_warning(str(folder))
        self.assertTrue(warning["edited"] and warning["cleaned"])
        self.assertIn("備份", warning["message"])
        self.service.settings["model"] = "small"
        result = self.service.process(str(folder), retranscribe=True)
        backup = Path(result["backup"])
        self.assertEqual((backup / paths["raw"].name).read_bytes(), old_raw)
        self.assertEqual((backup / paths["cleaned"].name).read_text(), "short cleaned")
        self.assertEqual((backup / "manual_revisions/edit.txt").read_text(), "short correction")
        self.assertFalse(paths["cleaned"].exists())
        self.assertEqual(read_json(self.root / '.llm_jobs/archive/old-job.json')['status'], 'stale')
        self.assertEqual(read_json(folder / "desktop_state.json")["attempts"][-1]["model"], "small")
        self.assertTrue(paths["raw"].is_file())

    def test_delete_meeting_only_removes_selected_folder(self):
        first = self.add()
        other = self.root / "other"
        other.mkdir()
        (other / "keep.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, '不是會議資料夾'):
            self.service.delete_meeting(str(other))
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        (first / "link").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.service.delete_meeting(str(self.root))
        shortcut = self.root / "shortcut"
        shortcut.symlink_to(first, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.service.delete_meeting(str(shortcut))
        with meeting_lock(first), self.assertRaisesRegex(ValueError, "正在另一個視窗"):
            self.service.delete_meeting(str(first))
        self.service.delete_meeting(str(first))
        self.assertFalse(first.exists())
        self.assertTrue((other / "keep.txt").exists())
        self.assertTrue((outside / "keep.txt").exists())

    def test_state_timestamp_uses_system_timezone_and_accepts_old_offset(self):
        from datetime import datetime
        stamp = datetime.fromisoformat(local_timestamp())
        self.assertEqual(stamp.utcoffset(), datetime.now().astimezone().utcoffset())
        old = datetime.fromisoformat('2026-09-07T09:30:00+08:00')
        self.assertLess(old, datetime.fromisoformat('2026-09-07T10:30:00+08:00'))
        folder = self.add()
        self.service.process(str(folder))
        saved = read_json(folder / 'desktop_state.json')['attempts'][-1]
        self.assertEqual(datetime.fromisoformat(saved['started_at']).utcoffset(), stamp.utcoffset())

    def test_settings_root_change_compares_resolved_paths(self):
        self.root.mkdir()
        self.assertFalse(self.service.settings_root_changed(str(self.root / '..' / self.root.name))['changed'])
        self.assertFalse(self.service.settings_root_changed(str(self.root))['changed'])
        self.assertTrue(self.service.settings_root_changed(str(self.home / 'elsewhere'))['changed'])

    def test_recommended_default_preserves_saved_model(self):
        with patch("src.platform_support.is_windows", return_value=True), \
             patch("src.desktop.service.is_windows", return_value=False), \
             patch("src.desktop.service.detect_nvidia", return_value=False):
            mac = DesktopService(self.repo, {"output_root": str(self.root), "whisper_root": str(self.whisper)})
            self.assertEqual(mac.settings_path, self.home / "config" / "desktop_settings.json")
            self.assertEqual(mac.settings["model"], "medium")
        with patch("src.desktop.service.is_windows", return_value=True), \
             patch("src.desktop.service.detect_nvidia", return_value=False):
            fresh = DesktopService(self.repo, {"output_root": str(self.root), "whisper_root": str(self.whisper)})
            self.assertEqual(fresh.settings["model"], "small")
            fresh.save_settings({**fresh.settings, "model": "medium"})
            again = DesktopService(self.repo)
            self.assertEqual(again.settings["model"], "medium")

    def test_missing_model_has_single_next_step(self):
        model_path = self.whisper / f"models/ggml-{self.service.settings['model']}.bin"
        model_path.unlink()
        with self.assertRaisesRegex(ValueError, "完成模型下載"):
            self.service.require_model()

    def test_import_retains_copy_and_never_overwrites(self):
        folder = self.add()
        meta = read_json(folder / "source_meta.json")
        self.assertEqual(meta["source_kind"], SourceKind.MANAGED_IMPORT.value)
        self.assertTrue(meta["retained_in_workspace"])
        saved = Path(meta["audio_path_for_core"])
        self.assertEqual(saved.read_bytes(), self.audio.read_bytes())
        with self.assertRaises(Exception):
            self.add()
        self.assertEqual(saved.read_bytes(), b"original audio")
        self.assertEqual(self.audio.read_bytes(), b"original audio")

    def test_import_uses_confirmed_meeting_time(self):
        folder = self.add()
        self.assertTrue(folder.name.startswith("2026-09-07_0930_"))
        self.assertEqual(self.service.row(folder)["date"], "2026-09-07 09:30")
        meeting_time = read_json(folder / "source_meta.json")["meeting_time"]
        self.assertTrue(meeting_time.startswith("2026-09-07T09:30"))
        self.assertEqual(
            datetime.fromisoformat(meeting_time).utcoffset(),
            datetime.now().astimezone().utcoffset(),
        )

    def test_inspect_hints_keep_filename_metadata_modified_priority(self):
        with patch('src.desktop.service.subprocess.run', side_effect=OSError('no metadata')) as probe:
            info = self.service.inspect_audio(str(self.audio), name_hint='2026-05-06_1430_討論.m4a',
                                              mtime_hint=1_700_000_000)
        self.assertEqual(info['title'], '2026-05-06_1430_討論')
        self.assertEqual(info['meeting_time'], '2026-05-06 14:30')
        self.assertEqual(info['time_source'], '檔名')
        self.assertFalse(any(
            call.args and "creation_time" in " ".join(str(part) for part in call.args[0])
            for call in probe.call_args_list
        ))
        with patch('src.desktop.service.subprocess.run', side_effect=OSError('no metadata')):
            info = self.service.inspect_audio(str(self.audio), name_hint='討論.m4a',
                                              mtime_hint=1_700_000_000)
        self.assertEqual(
            info['meeting_time'],
            datetime.fromtimestamp(1_700_000_000).astimezone().strftime('%Y-%m-%d %H:%M'),
        )
        self.assertIn('原檔修改時間', info['time_source'])
        metadata = SimpleNamespace(stdout=json.dumps({'format': {'tags': {
            'creation_time': '2024-02-03T04:05:00Z'}}}))
        with patch('src.desktop.service.subprocess.run', return_value=metadata):
            info = self.service.inspect_audio(str(self.audio), name_hint='討論.m4a',
                                              mtime_hint=1_700_000_000)
        self.assertEqual(
            info['meeting_time'],
            datetime.fromisoformat('2024-02-03T04:05:00+00:00').astimezone().strftime('%Y-%m-%d %H:%M'),
        )
        self.assertEqual(info['time_source'], '音訊 metadata')

    def test_pacific_timezone_converts_utc_creation_time_for_import_and_list(self):
        pacific = timezone(timedelta(hours=-8), "PST")
        metadata = SimpleNamespace(stdout=json.dumps({'format': {'tags': {
            'creation_time': '2026-12-05T03:14:09Z'}}}))
        with patch('src.desktop.service.local_timezone', return_value=pacific), \
             patch('src.desktop.service.subprocess.run', return_value=metadata):
            info = self.service.inspect_audio(str(self.audio), name_hint='pacific-meeting.m4a')
            self.assertEqual(info['meeting_time'], '2026-12-04 19:14')
            self.assertEqual(info['time_source'], '音訊 metadata')
            folder = Path(self.service.import_audio(
                str(self.audio), 'Pacific Meeting', info['meeting_time']
            )['meeting']['id'])
        self.assertTrue(folder.name.startswith('2026-12-04_1914_'))
        self.assertEqual(self.service.row(folder)['date'], '2026-12-04 19:14')
        self.assertEqual(read_json(folder / 'source_meta.json')['meeting_time'], '2026-12-04T19:14-08:00')

    def test_inspect_windows_without_nvidia_simulation(self):
        with patch('src.platform_support.is_windows', return_value=True), \
             patch('src.desktop.service.is_windows', return_value=True), \
             patch('src.desktop.service.detect_nvidia', return_value=False), \
             patch('src.desktop.service.subprocess.run', side_effect=OSError('ffprobe unavailable')):
            info = self.service.inspect_audio(str(self.audio), name_hint='2026-05-06_1430_討論.m4a')
        self.assertEqual(info['meeting_time'], '2026-05-06 14:30')

    def _real_ffprobe(self):
        fake = (REPO / "tests/fake_bin").resolve()
        search = os.pathsep.join(
            item for item in os.environ.get("PATH", "").split(os.pathsep)
            if item and Path(item).resolve() != fake
        )
        return shutil.which("ffprobe", path=search)

    def test_inspect_missing_audio_is_not_reported_as_unsupported_format(self):
        missing = self.home / "missing-meeting.wav"
        with self.assertRaisesRegex(ValueError, "找不到檔案") as caught:
            self.service.inspect_audio(str(missing))
        self.assertNotIn("請選擇 m4a", str(caught.exception))
        folder = self.home / "not-a-file.wav"
        folder.mkdir()
        with self.assertRaisesRegex(ValueError, "找不到檔案"):
            self.service.inspect_audio(str(folder))
        notes = self.home / "notes.txt"
        notes.write_text("not audio", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "請選擇 m4a、wav、mp3"):
            self.service.inspect_audio(str(notes))

    def test_empty_or_corrupt_audio_is_rejected_before_creating_meeting(self):
        empty = self.home / "empty.wav"
        empty.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "空的"):
            self.service.import_audio(str(empty), "空白錄音", "2026-05-06 14:30")
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))

        with patch("src.desktop.service.find_executable", side_effect=FileNotFoundError("ffprobe")):
            info = self.service.inspect_audio(str(self.audio))
        self.assertEqual(info["path"], str(self.audio.resolve()))

    def test_corrupt_audio_is_rejected_when_ffprobe_can_read_it(self):
        real_ffprobe = self._real_ffprobe()
        if not real_ffprobe:
            self.skipTest("ffprobe is unavailable")
        corrupt = self.home / "corrupt.wav"
        corrupt.write_bytes(b"not an audio file")
        with patch("src.desktop.service.find_executable", return_value=Path(real_ffprobe)):
            with self.assertRaisesRegex(ValueError, "損壞"):
                self.service.import_audio(str(corrupt), "損壞錄音", "2026-05-06 14:30")
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))

        import io
        import wave
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(b"\x00\x00" * 800)
        synthetic = self.home / "synthetic.wav"
        synthetic.write_bytes(buffer.getvalue())
        with patch("src.desktop.service.find_executable", return_value=Path(real_ffprobe)):
            info = self.service.inspect_audio(str(synthetic), name_hint="2026-05-06_1430_合成.wav")
        self.assertEqual(info["title"], "2026-05-06_1430_合成")

    def test_import_cleaned_missing_or_directory_path_has_plain_error(self):
        folder = self.prepared()
        missing = self.home / "missing-cleaned.txt"
        with self.assertRaisesRegex(ValueError, "找不到清洗稿") as caught:
            self.service.import_cleaned(str(folder), str(missing))
        self.assertNotIn("Errno", str(caught.exception))
        self.assertNotIn("No such file", str(caught.exception))
        directory = self.home / "cleaned-dir"
        directory.mkdir()
        with self.assertRaisesRegex(ValueError, "資料夾"):
            self.service.import_cleaned(str(folder), str(directory))

    def test_import_enospc_has_chinese_message(self):
        failure = WorkspaceError(WorkspaceStage.PERSIST_SOURCE, 'copy failed',
                                 OSError(errno.ENOSPC, 'No space left on device'))
        with patch('src.desktop.service.create_workspace', side_effect=failure):
            with self.assertRaisesRegex(ValueError, '會議資料夾空間不足'):
                self.service.import_audio(str(self.audio), 'sample', '2026-05-06 14:30')

    def test_duplicate_import_identifies_existing_meeting_without_overwrite(self):
        folder = self.add()
        before = {path.relative_to(folder): path.read_bytes() for path in folder.rglob('*') if path.is_file()}
        with self.assertRaises(DuplicateImportError) as caught:
            self.add()
        payload = public_error(caught.exception)
        self.assertEqual(payload['existing_meeting'], {'id': str(folder), 'title': '中文 AI 會議'})
        self.assertIn('不會覆蓋原本的檔案', payload['error'])
        self.assertNotIn(str(folder), payload['error'])
        self.assertEqual(before, {path.relative_to(folder): path.read_bytes() for path in folder.rglob('*') if path.is_file()})

    def test_duplicate_import_detects_same_audio_after_rename_or_new_time(self):
        folder = self.add()
        renamed = self.home / "renamed-copy.m4a"
        renamed.write_bytes(self.audio.read_bytes())
        with self.assertRaises(DuplicateImportError) as caught:
            self.service.import_audio(str(renamed), "另一個名稱", "2026-09-08 11:00")
        payload = public_error(caught.exception)
        self.assertEqual(payload['existing_meeting'], {'id': str(folder), 'title': '中文 AI 會議'})
        self.assertIn('已經匯入過了', payload['error'])
        self.assertEqual(len(self.service.meetings()['meetings']), 1)
        other = self.home / "different.m4a"
        other.write_bytes(b"different synthetic audio")
        created = Path(self.service.import_audio(str(other), "另一場合成會議", "2026-09-08 11:00")["meeting"]["id"])
        self.assertTrue(created.is_dir())
        self.assertEqual(len(self.service.meetings()['meetings']), 2)
        self.assertEqual(read_json(folder / "source_meta.json")["audio_sha256"], digest(self.audio))

    def test_legacy_meeting_without_hash_still_blocks_same_audio(self):
        folder = self.add()
        meta_path = folder / "source_meta.json"
        meta = read_json(meta_path)
        meta.pop("audio_sha256", None)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        renamed = self.home / "legacy-rename.m4a"
        renamed.write_bytes(self.audio.read_bytes())
        with self.assertRaises(DuplicateImportError) as caught:
            self.service.import_audio(str(renamed), "舊場次改名", "2026-10-01 08:00")
        self.assertEqual(caught.exception.meeting['id'], str(folder))
        self.assertEqual(len(self.service.meetings()['meetings']), 1)

    def test_audio_hash_reads_in_chunks(self):
        folder = self.add()
        source = Path(read_json(folder / "source_meta.json")["audio_path_for_core"])
        reads = []
        original_open = Path.open

        def tracking_open(self, *args, **kwargs):
            handle = original_open(self, *args, **kwargs)
            if self == source:
                original_read = handle.read

                def read(size=-1):
                    reads.append(size)
                    return original_read(size)

                handle.read = read
            return handle

        with patch.object(Path, "open", tracking_open):
            self.assertEqual(digest(source), read_json(folder / "source_meta.json")["audio_sha256"])
        self.assertTrue(reads)
        self.assertTrue(all(size == 1024 * 1024 for size in reads[:-1] or reads))
        self.assertLessEqual(max(reads), 1024 * 1024)

    def test_legacy_meeting_hash_is_written_back_and_not_recomputed(self):
        folder = self.add()
        meta_path = folder / "source_meta.json"
        meta = read_json(meta_path)
        meta.pop("audio_sha256", None)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        source = Path(read_json(meta_path)["audio_path_for_core"])
        other = self.home / "other-size.m4a"
        other.write_bytes(b"different synthetic audio with another length")
        hashed = []
        original_digest = digest

        def tracking_digest(path):
            hashed.append(Path(path).resolve())
            return original_digest(path)

        with patch("src.desktop.service.digest", side_effect=tracking_digest), \
             patch("src.desktop.service.cached_digest", side_effect=tracking_digest):
            created = Path(self.service.import_audio(str(other), "另一場不同大小", "2026-10-02 09:00")["meeting"]["id"])
        self.assertTrue(created.is_dir())
        self.assertNotIn(source.resolve(), hashed)
        self.assertEqual(read_json(meta_path).get("audio_sha256"), None)

        same_size = self.home / "same-size-other.m4a"
        same_size.write_bytes(b"x" * source.stat().st_size)
        hashed.clear()
        with patch("src.desktop.service.digest", side_effect=tracking_digest), \
             patch("src.desktop.service.cached_digest", side_effect=tracking_digest):
            created_same = Path(self.service.import_audio(str(same_size), "同大小不同內容", "2026-10-02 10:00")["meeting"]["id"])
        self.assertTrue(created_same.is_dir())
        self.assertIn(source.resolve(), hashed)
        self.assertEqual(read_json(meta_path)["audio_sha256"], digest(source))

        hashed.clear()
        renamed = self.home / "legacy-again.m4a"
        renamed.write_bytes(self.audio.read_bytes())
        with patch("src.desktop.service.digest", side_effect=tracking_digest), \
             patch("src.desktop.service.cached_digest", side_effect=tracking_digest):
            with self.assertRaises(DuplicateImportError):
                self.service.import_audio(str(renamed), "舊場次再匯入", "2026-10-02 11:00")
        self.assertNotIn(source.resolve(), hashed)
        self.assertEqual(len(self.service.meetings()["meetings"]), 3)

    def test_legacy_hash_write_back_failure_does_not_block_import(self):
        folder = self.add()
        meta_path = folder / "source_meta.json"
        meta = read_json(meta_path)
        original_meta = dict(meta)
        meta.pop("audio_sha256", None)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        other = self.home / "writeback-other.m4a"
        other.write_bytes(b"y" * self.audio.stat().st_size)
        real_atomic = atomic_json

        def guarded_atomic(path, payload):
            if Path(path) == meta_path:
                raise OSError("permission denied")
            return real_atomic(path, payload)

        with patch("src.desktop.service.atomic_json", side_effect=guarded_atomic):
            created = Path(self.service.import_audio(str(other), "回寫失敗仍可匯入", "2026-10-03 09:00")["meeting"]["id"])
        self.assertTrue(created.is_dir())
        self.assertNotIn("audio_sha256", read_json(meta_path))
        self.assertEqual(read_json(meta_path)["source_original_path"], original_meta["source_original_path"])
        renamed = self.home / "writeback-legacy-rename.m4a"
        renamed.write_bytes(self.audio.read_bytes())
        with self.assertRaises(DuplicateImportError) as caught:
            self.service.import_audio(str(renamed), "回寫失敗仍擋重複", "2026-10-03 10:00")
        self.assertEqual(caught.exception.meeting["id"], str(folder))

    def test_row_files_are_existing_paths_only(self):
        folder = self.add()
        paths = self.service.paths(folder)
        self.assertEqual(self.service.row(folder)['files'], {})
        paths['raw'].write_text('raw', encoding='utf-8')
        paths['srt'].write_text('srt', encoding='utf-8')
        self.assertEqual(self.service.row(folder)['files'],
                         {'raw': str(paths['raw']), 'srt': str(paths['srt'])})

    def test_transcription_resume_does_not_rerun_whisper(self):
        folder = self.prepared()
        paths = self.service.paths(folder)
        original = {key: digest(path) for key, path in paths.items() if path.exists()}
        with patch.dict(os.environ, {"FAIL_WHISPER": "1"}):
            result = self.service.process(str(folder))
        self.assertTrue(result["meeting"]["prepared"])
        self.assertEqual(original, {key: digest(path) for key, path in paths.items() if path.exists()})
        self.assertEqual(len(read_json(folder / "desktop_state.json")["attempts"]), 2)

    def test_failed_transcription_retries_without_reimport(self):
        folder = self.add()
        with patch.dict(os.environ, {"FAIL_WHISPER": "1"}):
            with self.assertRaises(Exception): self.service.process(str(folder))
        self.assertIn("失敗", self.service.row(folder)["status"])
        self.assertTrue(Path(read_json(folder / "source_meta.json")["audio_path_for_core"]).exists())
        self.assertTrue(self.service.process(str(folder))["meeting"]["prepared"])
        self.assertEqual(self.service.row(folder)["error"], "")
        self.assertNotIn("失敗", self.service.row(folder)["status"])
        self.assertFalse((folder / ".desktop.lock").exists())

    def test_startup_removes_only_old_known_work_and_lock(self):
        folder = self.add()
        old = folder / (".whisper-work-" + "a" * 32)
        old.mkdir()
        (old / "model.bin").write_bytes(b"model")
        keep = folder / ".whisper-work-other"
        keep.mkdir()
        legacy_lock = folder / ".desktop.lock"
        legacy_lock.write_bytes(b"\0")
        local = self.home / "data" / "transcription" / (".whisper-work-" + "b" * 32)
        local.mkdir(parents=True)
        recent = self.home / "data" / "transcription" / (".whisper-work-" + "c" * 32)
        recent.mkdir()
        stale = time.time() - 2 * 24 * 60 * 60
        os.utime(local, (stale, stale))
        DesktopService(self.repo, self.service.settings)
        self.assertFalse(old.exists())
        self.assertFalse(legacy_lock.exists())
        self.assertFalse(local.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(keep.exists())

    def test_transcription_error_state_preserves_user_message(self):
        cases = [
            (TranscriptionError(Stage.TRANSCRIBE, "Windows 版 whisper-cli 無法接收中文提示詞；請改用純英文提示詞。"), "Windows 版 whisper-cli 無法接收中文提示詞；請改用純英文提示詞。"),
            (ValueError("缺少：模型。請到設定確認路徑與模型。"), "缺少：模型。請到設定確認路徑與模型。"),
            (TranscriptionError(Stage.TRANSCRIBE, "模型所在磁碟空間不足，請清出空間後重試。"), "模型所在磁碟空間不足，請清出空間後重試。"),
            (PermissionError("[WinError 5] Access is denied: private text"), "處理未完成。請檢查音檔、模型與磁碟空間後重試。"),
            (TranscriptionError(Stage.TRANSCRIBE, "whisper-cli failed", exit_code=2), "處理未完成。請檢查音檔、模型與磁碟空間後重試。"),
        ]
        folder = self.add()
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                with patch.object(self.service, "environment", return_value={"checks": []}), \
                     patch("src.desktop.service.transcribe", side_effect=error):
                    with self.assertRaises(type(error)):
                        self.service.process(str(folder))
                self.assertEqual(read_json(folder / "desktop_state.json")["error"], expected)

    def test_packaged_log_records_legacy_cleanup_reason(self):
        folder = self.add()
        (folder / (".whisper-work-" + "d" * 32)).mkdir()
        launch = logging.getLogger("meeting_desk.launch")
        previous = list(launch.handlers)
        try:
            _configure_packaged_log(self.home / "data")
            with patch("src.desktop.service.is_frozen", return_value=True), \
                 patch("src.desktop.service.shutil.rmtree",
                       side_effect=PermissionError("locked: token=example-secret")):
                DesktopService(self.repo, self.service.settings)
            for handler in launch.handlers:
                handler.flush()
            content = (self.home / "data" / "logs" / "meeting-desk.log").read_text(encoding="utf-8")
            self.assertIn("舊暫存清理失敗（PermissionError: locked: token=[已遮蔽]）", content)
            self.assertNotIn("example-secret", content)
        finally:
            for handler in launch.handlers:
                if handler not in previous:
                    launch.removeHandler(handler)
                    handler.close()

    def test_ffmpeg_request_uses_default_or_resolved_executable(self):
        for resolved in (None, self.home / "ffmpeg.exe"):
            with self.subTest(resolved=resolved):
                folder = self.add()
                with patch("src.desktop.service.find_executable",
                           side_effect=lambda name, **kwargs: resolved if name == "ffmpeg" else real_find_executable(name, **kwargs)), \
                     patch.object(self.service, "environment", return_value={"checks": []}), \
                     patch("src.desktop.service.transcribe", side_effect=RuntimeError("擷取請求")) as transcribe:
                    with self.assertRaisesRegex(RuntimeError, "擷取請求"):
                        self.service.process(str(folder))
                self.assertEqual(transcribe.call_args.args[0].ffmpeg, resolved or Path("ffmpeg"))
                shutil.rmtree(folder)

    def test_cancellation_keeps_audio_and_can_resume(self):
        folder = self.add()
        controller = CancellationController()
        controller.cancel()
        with self.assertRaises(OperationCancelled): self.service.process(str(folder), controller.token)
        self.assertEqual(read_json(folder / "desktop_state.json")["status"], "cancelled")
        self.assertTrue(self.audio.exists())
        self.assertTrue(self.service.process(str(folder))["meeting"]["prepared"])

    def test_changed_prepared_or_raw_is_blocked(self):
        folder = self.prepared()
        self.service.paths(folder)["raw"].write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.service.handoff(str(folder), "test")

    def test_handoff_import_review_and_summary(self):
        folder = self.prepared()
        paths = self.service.paths(folder)
        packet = self.service.handoff(str(folder), "test")
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        self.assertTrue(os.path.samefile(packet["text"], packet["path"]))
        self.assertEqual(job["stage"], "clean")
        self.assertEqual([item["id"] for item in job["segments"]["items"]], ["seg-01"])
        self.assertNotIn("private vocabulary", Path(packet["path"]).read_text(encoding="utf-8"))
        self.assertIn("private vocabulary", Path(job["profile"]["path"]).read_text(encoding="utf-8"))
        self.assertTrue(Path(packet["path"]).is_file())
        cleaned = self.home / "result.txt"
        cleaned.write_text(paths["prepared"].read_text(encoding="utf-8") + "。", encoding="utf-8")
        result = self.service.import_cleaned(str(folder), str(cleaned))
        self.assertFalse(result["meeting"]["reviewed"])
        with self.assertRaises(ValueError): self.service.handoff(str(folder), "test", summary=True)
        self.assertEqual(list((self.root / ".llm_jobs" / "inbox").glob("notes-*.json")), [])
        result = self.service.review(str(folder))
        self.assertTrue(result["meeting"]["reviewed"])
        self.assertIn(result["notes_job"]["job_id"], result["notes_job"]["agent_instruction"])
        self.assertIn(result["notes_job"]["path"], result["notes_job"]["agent_instruction"])
        summary = self.service.handoff(str(folder), "test", summary=True)
        self.assertIn("會議記錄工作", summary["agent_instruction"])
        self.assertIn(summary["job_id"], summary["agent_instruction"])
        self.assertIn(summary["path"], summary["agent_instruction"])
        self.assertNotIn(paths["cleaned"].read_text(encoding="utf-8"), summary["agent_instruction"])
        notes = json.loads(Path(summary["path"]).read_text(encoding="utf-8"))
        self.assertTrue(os.path.samefile(summary["text"], summary["path"]))
        self.assertEqual(notes["stage"], "notes")
        self.assertIn("不要寫入 Notion", notes["instructions"])
        self.assertNotIn(paths["cleaned"].read_text(encoding="utf-8"), Path(summary["path"]).read_text(encoding="utf-8"))
        paths["cleaned"].write_text("externally changed", encoding="utf-8")
        self.assertFalse(self.service.row(folder)["reviewed"])
        with self.assertRaises(ValueError): self.service.handoff(str(folder), "test", summary=True)

    def test_review_automatically_creates_notes_job(self):
        folder = self.prepared()
        paths = self.service.paths(folder)
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean.txt"
        cleaned.write_text(paths["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))

        result = self.service.review(str(folder))

        self.assertFalse(result["notes_job_error"])
        self.assertFalse(result["notes_job_skipped"])
        notes_files = list((self.root / ".llm_jobs" / "inbox").glob("notes-*.json"))
        self.assertEqual(len(notes_files), 1)
        job = json.loads(notes_files[0].read_text(encoding="utf-8"))
        self.assertEqual(job["stage"], "notes")
        self.assertTrue(os.path.samefile(job["inputs"]["cleaned"]["path"], paths["cleaned"]))
        self.assertEqual(result["notes_job"]["job_id"], job["job_id"])
        self.assertIn("會議記錄工作已建立", result["next_step"])
        self.assertIn("交給 AI 助理產出結果", result["meeting"]["next_step"])
        self.assertIn("匯入會議記錄", result["meeting"]["next_step"])

    def test_import_notes_without_outbox_result_guides_handoff(self):
        folder, _ = self._reviewed_folder_with_notes_job()
        with self.assertRaisesRegex(ValueError, "AI 助理尚未產出.*查看或複製.*交接.*再匯入"):
            self.service.import_notes(str(folder))

    def test_review_reuses_notes_job_for_same_cleaned_hash(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        first = self.service.review(str(folder))["notes_job"]["job_id"]

        state = read_json(folder / "desktop_state.json")
        state["quality"]["status"] = "pending_review"
        state["status"] = "review"
        state["error"] = ""
        (folder / "desktop_state.json").write_text(json.dumps(state), encoding="utf-8")
        second = self.service.review(str(folder))

        self.assertEqual(second["notes_job"]["job_id"], first)
        self.assertTrue(second["notes_job"]["deduplicated"])
        self.assertEqual(len(list((self.root / ".llm_jobs" / "inbox").glob("notes-*.json"))), 1)

    def _reviewed_folder_with_notes_job(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        result = self.service.review(str(folder))
        return folder, result["notes_job"]

    def test_summary_rebuilds_notes_job_for_different_profile_and_stales_old(self):
        folder, first = self._reviewed_folder_with_notes_job()
        second = self.service.handoff(str(folder), "other", summary=True)

        self.assertFalse(second["deduplicated"])
        self.assertNotEqual(first["job_id"], second["job_id"])
        old = self.root / ".llm_jobs" / "archive" / Path(first["path"]).name
        self.assertTrue(old.is_file())
        self.assertEqual(read_json(old)["status"], "stale")
        new_job = read_json(Path(second["path"]))
        state = read_json(folder / "desktop_state.json")
        self.assertEqual(state["notes_profile"], new_job["profile"]["key"])
        self.assertEqual(state["profile"], "test")

    def test_summary_reuses_notes_job_when_profile_matches(self):
        folder, first = self._reviewed_folder_with_notes_job()
        second = self.service.handoff(str(folder), "", summary=True)

        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual(read_json(folder / "desktop_state.json")["profile"], "test")

    def test_summary_rejects_different_profile_when_notes_job_running(self):
        folder, first = self._reviewed_folder_with_notes_job()
        job_path = Path(first["path"])
        job = read_json(job_path)
        job["status"] = "running"
        job_path.write_text(json.dumps(job), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "不同格式或背景提示詞.*正在執行"):
            self.service.handoff(str(folder), "other", summary=True)
        self.assertEqual(read_json(job_path)["status"], "running")
        self.assertEqual(read_json(folder / "desktop_state.json")["profile"], "test")

    def test_review_succeeds_but_reports_notes_job_failure(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        (self.repo / "docs" / "meeting-summary-spec.md").unlink()

        result = self.service.review(str(folder))

        self.assertTrue(result["meeting"]["reviewed"])
        self.assertIn("自動建立會議記錄工作失敗", result["notes_job_error"])
        self.assertIn("自動建立會議記錄工作失敗", result["meeting"]["error"])
        self.assertEqual(list((self.root / ".llm_jobs" / "inbox").glob("notes-*.json")), [])
        (self.repo / "docs" / "meeting-summary-spec.md").write_text("# 會議記錄規格\ncoverage rules\n", encoding="utf-8")
        retried = self.service.handoff(str(folder), "test", summary=True)
        self.assertTrue(retried["job_id"])
        self.assertEqual(retried["meeting"]["error"], "")
        self.assertEqual(read_json(folder / "desktop_state.json")["error"], "")

    def test_review_uses_manual_cleaned_revision_as_notes_input(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        self.edit(folder, "cleaned", cleaned.read_text(encoding="utf-8") + " 人工訂正 ProjectX。")

        self.service.review(str(folder))

        job_path = next((self.root / ".llm_jobs" / "inbox").glob("notes-*.json"))
        job = json.loads(job_path.read_text(encoding="utf-8"))
        self.assertIn("manual_revisions", job["inputs"]["cleaned"]["path"])
        self.assertEqual(Path(job["inputs"]["cleaned"]["path"]).read_text(encoding="utf-8"),
                         self.service.effective(folder)["cleaned"].read_text(encoding="utf-8"))

    def test_short_cleaned_rejected_without_writing(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        cleaned = self.home / "summary.txt"
        cleaned.write_text("短摘要", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "20%"):
            self.service.import_cleaned(str(folder), str(cleaned))
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())
        self.assertEqual(cleaned.read_text(encoding="utf-8"), "短摘要")

    def test_revalidate_existing_legacy_cleaned_without_overwrite(self):
        folder = self.prepared()
        paths = self.service.paths(folder)
        paths["cleaned"].write_text(paths["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        before = digest(paths["cleaned"])
        self.assertFalse(self.service.row(folder)["reviewed"])
        self.service.handoff(str(folder), "test")
        self.service.import_cleaned(str(folder), str(paths["cleaned"]))
        self.service.review(str(folder))
        self.assertEqual(digest(paths["cleaned"]), before)
        self.assertTrue(self.service.row(folder)["reviewed"])

    def test_invalid_profile_and_outside_folder_blocked(self):
        folder = self.prepared()
        with self.assertRaises(ValueError): self.service.handoff(str(folder), "missing")
        with self.assertRaises(ValueError): self.service.folder(str(self.home))
        with self.assertRaises(ValueError): self.service.handoff(str(folder), "new")

    def test_lock_prevents_second_writer(self):
        folder = self.add()
        with meeting_lock(folder):
            with self.assertRaises(ValueError): self.service.process(str(folder))

    def test_bad_workspace_does_not_hide_other_meetings(self):
        good = self.add()
        bad = self.root / "2026-09-07_1000_broken"
        bad.mkdir()
        (bad / "source_meta.json").write_text("broken", encoding="utf-8")
        listing = self.service.meetings()
        self.assertEqual(listing["warnings"], [])
        self.assertEqual(len(listing["meetings"]), 2)
        self.assertTrue(any(os.path.samefile(row["id"], good) for row in listing["meetings"]))
        self.assertEqual(next(row for row in listing["meetings"] if os.path.samefile(row["id"], bad))["status"], "需要整理")

    def test_legacy_multiple_raws_can_be_selected_and_processed(self):
        good = self.add()
        legacy = self.root / "2026-09-07_1100_虛構例會"
        legacy.mkdir()
        for name in ("alpha", "beta"):
            (legacy / f"{name}_transcription.txt").write_text("虛構測試文字。\n", encoding="utf-8")
            (legacy / f"{name}_transcription.srt").write_text(
                "1\n00:00:00,000 --> 00:00:02,000\n虛構測試文字。\n", encoding="utf-8")
        before = dispatch(self.service, {"action": "list"})
        self.assertEqual(before["warnings"], [])
        self.assertEqual(len(before["meetings"]), 2)
        self.assertTrue(any(os.path.samefile(row["id"], good) for row in before["meetings"]))
        troubled = next(row for row in before["meetings"] if os.path.samefile(row["id"], legacy))
        self.assertEqual(troubled["status"], "需要整理")
        self.assertTrue(troubled["needs_organization"])
        self.assertIn("2 份", troubled["organization_message"])
        self.assertEqual(len(troubled["raw_candidates"]), 2)
        self.assertFalse((legacy / "desktop_state.json").exists())
        with self.assertRaises(ValueError):
            self.service.select_raw(str(legacy), "missing_transcription.txt")
        chosen = dispatch(self.service, {"action": "select_raw", "folder": str(legacy),
                                         "filename": "beta_transcription.txt"})["meeting"]
        self.assertFalse(chosen["needs_organization"])
        self.assertTrue(chosen["raw"])
        restarted = DesktopService(self.repo, self.service.settings)
        self.assertEqual(restarted.paths(legacy)["raw"].name, "beta_transcription.txt")
        self.assertEqual(restarted.preview(str(legacy), "raw")["text"], "虛構測試文字。\n")
        restarted.process(str(legacy))
        self.assertTrue(restarted.row(legacy)["prepared"])
        self.assertTrue(restarted.handoff(str(legacy))["job_id"])
        self.assertTrue((legacy / "alpha_transcription.txt").exists())
        (legacy / "beta_transcription.txt").unlink()
        missing = restarted.row(legacy)
        self.assertTrue(missing["needs_organization"])
        self.assertIn("已不存在", missing["organization_message"])

    def test_missing_source_is_local_meeting_issue(self):
        good = self.add()
        missing = self.root / "2026-09-07_1200_虛構空來源"
        missing.mkdir()
        (missing / "source_meta.json").write_text("{}", encoding="utf-8")
        listing = self.service.meetings()
        self.assertEqual(listing["warnings"], [])
        self.assertEqual(len(listing["meetings"]), 2)
        self.assertTrue(any(os.path.samefile(row["id"], good) for row in listing["meetings"]))
        self.assertEqual(next(row for row in listing["meetings"] if os.path.samefile(row["id"], missing))["status"], "需要整理")

    def test_missing_model_preserves_import_for_later(self):
        folder = self.add()
        (self.whisper / f"models/ggml-{self.service.settings['model']}.bin").unlink()
        with self.assertRaisesRegex(ValueError, "模型"):
            self.service.process(str(folder))
        self.assertEqual(len(self.service.meetings()["meetings"]), 1)
        self.assertTrue(Path(read_json(folder / "source_meta.json")["audio_path_for_core"]).exists())

    def edit(self, folder, kind, text):
        preview = self.service.preview(str(folder), kind)
        return self.service.save_edit(str(folder), kind, preview["token"], text=text)

    def timeline(self, folder):
        path = self.service.paths(folder)["srt"]
        original = "7\r\n00:00:01,250 --> 00:00:04,500\r\n第一段 API 名稱\r\n\r\n9\r\n00:00:05,000 --> 00:00:08,990\r\n第二段\r\n多行字幕\r\n"
        path.write_bytes(original.encode("utf-8"))
        return path, path.read_bytes()

    def test_rename_updates_display_and_handoff_without_renaming_files(self):
        folder = self.prepared()
        original_files = sorted(p.name for p in folder.iterdir())
        original_hashes = {k: digest(p) for k, p in self.service.paths(folder).items() if p.is_file()}
        self.service.rename(str(folder), "新的 AI 會議名稱", self.service.row(folder)["title"])
        self.assertEqual(self.service.meetings()["meetings"][0]["title"], "新的 AI 會議名稱")
        self.assertEqual(original_files, sorted(p.name for p in folder.iterdir()))
        self.assertEqual(original_hashes, {k: digest(p) for k, p in self.service.paths(folder).items() if p.is_file()})
        job = json.loads(Path(self.service.handoff(str(folder), "test")["path"]).read_text(encoding="utf-8"))
        self.assertEqual(job["meeting_title"], "新的 AI 會議名稱")
        with self.assertRaisesRegex(ValueError, "已在別處更新"):
            self.service.rename(str(folder), "過期名稱", "中文 AI 會議")
        for invalid in ["  ", "不合法\n名稱", "字" * 201]:
            with self.assertRaises(ValueError): self.service.rename(str(folder), invalid, "新的 AI 會議名稱")

    def test_corrected_text_survives_restart_and_is_used_for_handoff(self):
        folder = self.prepared()
        paths = self.service.paths(folder)
        before = {k: digest(p) for k, p in paths.items() if p.is_file()}
        text = "人工修正 ProjectX API 名稱，保留繁體中文。"
        result = self.edit(folder, "prepared", text)
        self.assertEqual(result["kind"], "corrected")
        self.assertTrue(result["meeting"]["corrected"])
        restarted = DesktopService(self.repo, self.service.settings)
        self.assertEqual(restarted.preview(str(folder), "corrected")["text"], text)
        packet = restarted.handoff(str(folder), "test")
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        self.assertEqual(job["inputs"]["transcript"]["role"], "corrected")
        self.assertEqual(Path(job["inputs"]["transcript"]["path"]).read_text(encoding="utf-8"), text)
        self.assertNotIn(text, packet["text"])
        self.assertEqual(before, {k: digest(p) for k, p in paths.items() if p.is_file()})

    def test_each_correction_preserves_previous_version(self):
        folder = self.prepared()
        self.edit(folder, "raw", "第一次訂正 API")
        first = self.service.preview(str(folder), "corrected")
        self.edit(folder, "corrected", "第二次訂正 API")
        state = read_json(folder / "desktop_state.json")
        self.assertEqual(len(state["edit_history"]), 2)
        self.assertEqual(Path(first["path"]).read_text(encoding="utf-8"), "第一次訂正 API")
        self.assertEqual(self.service.preview(str(folder), "corrected")["text"], "第二次訂正 API")

    def test_stale_editor_cannot_overwrite_newer_correction(self):
        folder = self.prepared()
        opened = self.service.preview(str(folder), "prepared")
        self.edit(folder, "prepared", "較新的訂正")
        with self.assertRaisesRegex(ValueError, "已有新版本"):
            self.service.save_edit(str(folder), "prepared", opened["token"], text="過期修改")
        self.assertEqual(self.service.preview(str(folder), "corrected")["text"], "較新的訂正")

    def test_srt_text_edits_preserve_every_time_number_and_original_byte(self):
        folder = self.prepared()
        original, original_bytes = self.timeline(folder)
        opened = self.service.preview(str(folder), "srt")
        edits = [{"id": c["id"], "text": "訂正 " + c["text"]} for c in opened["cues"]]
        self.service.save_edit(str(folder), "srt", opened["token"], cues=edits)
        saved = self.service.preview(str(folder), "srt")
        self.assertEqual(original.read_bytes(), original_bytes)
        self.assertEqual([(c["number"], c["time"]) for c in opened["cues"]],
                         [(c["number"], c["time"]) for c in saved["cues"]])
        self.assertEqual([c["text"] for c in saved["cues"]], [c["text"] for c in edits])
        packet = self.service.handoff(str(folder), "test")
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        self.assertEqual(job["inputs"]["srt"]["role"], "corrected")
        self.assertTrue(os.path.samefile(job["inputs"]["srt"]["path"], saved["path"]))
        self.assertIn("訂正 第一段 API 名稱", Path(saved["path"]).read_text(encoding="utf-8"))
        self.assertTrue(any(os.path.samefile(saved["path"], path) for path in packet["files"]))
        self.assertNotIn("訂正 第一段 API 名稱", packet["text"])

    def test_srt_rejects_times_order_counts_and_timestamp_injection(self):
        folder = self.prepared()
        path, before = self.timeline(folder)
        opened = self.service.preview(str(folder), "srt")
        valid = [{"id": c["id"], "text": c["text"]} for c in opened["cues"]]
        invalid_sets = [
            [{**valid[0], "time": "00:00:00,000 --> 99:00:00,000"}, valid[1]],
            list(reversed(valid)), valid[:1], valid + [valid[0]],
            [{"id": 0, "text": "新增\n\n99\n00:00:00,000 --> 00:00:01,000\n假字幕"}, valid[1]],
            [{"id": 0, "text": ""}, valid[1]],
        ]
        for cues in invalid_sets:
            with self.subTest(cues=cues), self.assertRaises(ValueError):
                self.service.save_edit(str(folder), "srt", opened["token"], cues=cues)
        with self.assertRaises(ValueError):
            self.service.save_edit(str(folder), "srt", opened["token"], text=opened["text"])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((folder / "manual_revisions").exists())

    def test_bad_srt_remains_readable_but_cannot_be_edited(self):
        folder = self.prepared()
        self.service.paths(folder)["srt"].write_text("1", encoding="utf-8")
        preview = self.service.preview(str(folder), "srt")
        self.assertFalse(preview["editable"])
        self.assertTrue(preview["text"])
        self.assertIn("格式", preview["edit_error"])

    def test_corrected_input_invalidates_old_handoff_and_confirmation(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        output = self.home / "clean.txt"
        output.write_text(self.service.preview(str(folder), "prepared")["text"], encoding="utf-8")
        self.service.import_cleaned(str(folder), str(output))
        self.service.review(str(folder))
        self.edit(folder, "prepared", "訂正後內容，有新專有名詞 ProjectX。")
        self.assertFalse(self.service.row(folder)["reviewed"])
        with self.assertRaises(ValueError): self.service.review(str(folder))
        with self.assertRaises(ValueError): self.service.import_cleaned(str(folder), str(output))
        with self.assertRaises(ValueError): self.service.handoff(str(folder), "test", summary=True)

    def test_cleaned_manual_edit_requires_new_review_and_summary_uses_it(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        output = self.home / "clean.txt"
        output.write_text(self.service.preview(str(folder), "prepared")["text"], encoding="utf-8")
        self.service.import_cleaned(str(folder), str(output))
        self.service.review(str(folder))
        original_path = self.service.paths(folder)["cleaned"]
        before = original_path.read_bytes()
        edited = output.read_text(encoding="utf-8") + " 加入人工訂正專有名詞 ProjectX。"
        self.edit(folder, "cleaned", edited)
        self.assertFalse(self.service.row(folder)["reviewed"])
        self.assertEqual(original_path.read_bytes(), before)
        self.service.review(str(folder))
        packet = self.service.handoff(str(folder), "test", summary=True)
        notes = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        self.assertEqual(Path(notes["inputs"]["cleaned"]["path"]).read_text(encoding="utf-8"), edited)
        self.assertNotIn(edited, packet["text"])

    def test_new_llm_result_after_input_edit_is_versioned(self):
        folder = self.prepared()
        first = self.home / "clean.txt"
        first.write_text(self.service.preview(str(folder), "prepared")["text"], encoding="utf-8")
        self.service.handoff(str(folder), "test")
        self.service.import_cleaned(str(folder), str(first))
        original = self.service.paths(folder)["cleaned"].read_bytes()
        self.edit(folder, "prepared", "新的來源內容，新模型名稱與 API。")
        self.service.handoff(str(folder), "test")
        first.write_text("新的來源內容，新模型名稱與 API，修正後。", encoding="utf-8")
        self.service.import_cleaned(str(folder), str(first))
        self.assertEqual(self.service.paths(folder)["cleaned"].read_bytes(), original)
        self.assertEqual(self.service.preview(str(folder), "cleaned")["text"], first.read_text(encoding="utf-8"))
        self.service.review(str(folder))

    def test_short_manual_cleaned_is_saved_but_cannot_be_approved(self):
        folder = self.prepared()
        cleaned = self.service.paths(folder)["cleaned"]
        cleaned.write_text(self.service.preview(str(folder), "prepared")["text"], encoding="utf-8")
        result = self.edit(folder, "cleaned", "短")
        self.assertTrue(result["warning"])
        self.assertEqual(self.service.preview(str(folder), "cleaned")["text"], "短")
        with self.assertRaises(ValueError): self.service.review(str(folder))

    def test_srt_edit_invalidates_previous_cleaning_packet(self):
        folder = self.prepared()
        self.timeline(folder)
        self.service.handoff(str(folder), "test")
        opened = self.service.preview(str(folder), "srt")
        edits = [{"id": c["id"], "text": "訂正 " + c["text"]} for c in opened["cues"]]
        self.service.save_edit(str(folder), "srt", opened["token"], cues=edits)
        cleaned = self.home / "clean.txt"
        cleaned.write_text(self.service.preview(str(folder), "prepared")["text"], encoding="utf-8")
        with self.assertRaises(ValueError): self.service.import_cleaned(str(folder), str(cleaned))

    def test_noop_edit_does_not_invalidate_handoff(self):
        folder = self.prepared()
        self.service.handoff(str(folder), "test")
        text = self.service.preview(str(folder), "prepared")["text"]
        result = self.edit(folder, "prepared", text)
        self.assertFalse(result["changed"])
        self.assertEqual(read_json(folder / "desktop_state.json")["handoff"]["status"], "ready")

    def test_editing_revision_does_not_allow_external_file_tampering(self):
        folder = self.prepared()
        self.edit(folder, "prepared", "人工訂正內容")
        path = Path(self.service.preview(str(folder), "corrected")["path"])
        path.write_text("外部變更", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "外部變更"):
            self.service.handoff(str(folder), "test")

    def write_outbox(self, packet, text, **overrides):
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        items = (job.get("segments") or {}).get("items")
        if items:
            texts = overrides.get("segment_texts", [text])
            returned = []
            for item, body in zip(items, texts):
                out = Path(overrides.get("output_path", item["outbox_path"]))
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(body, encoding="utf-8")
                returned.append({
                    "id": item["id"], "output_order": item["output_order"],
                    "path": str(out.resolve()), "sha256": overrides.get("sha256", digest(out)),
                })
            result = {"segments": returned}
        else:
            out = Path(overrides.get("output_path", job["expected_output"]["outbox_path"]))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            result = {"output": {"path": str(out.resolve()), "sha256": overrides.get("sha256", digest(out))}}
        result.update(schema_version=1, job_id=overrides.get("job_id", job["job_id"]),
                      stage=overrides.get("stage", "clean"), status=overrides.get("status", "done"))
        if "message" in overrides:
            result["message"] = overrides["message"]
        Path(job["expected_output"]["result_path"]).write_text(json.dumps(result), encoding="utf-8")
        return job

    def test_clean_job_imports_outbox_without_embedding_transcript(self):
        folder = self.prepared()
        (folder / "meeting_vocab.md").write_text("ProjectX\n", encoding="utf-8")
        raw = self.service.paths(folder)["raw"].read_bytes()
        packet = self.service.handoff(str(folder), "test")
        job = self.write_outbox(packet, self.service.paths(folder)["prepared"].read_text(encoding="utf-8") + "。")
        self.assertTrue(os.path.samefile(job["inputs"]["vocab"]["path"], folder / "meeting_vocab.md"))
        self.assertNotIn("transcript for", Path(packet["path"]).read_text(encoding="utf-8"))
        imported = self.service.import_job(str(folder))
        self.assertFalse(imported["meeting"]["reviewed"])
        self.assertTrue(imported["meeting"]["cleaned"])
        self.assertEqual(self.service.paths(folder)["raw"].read_bytes(), raw)
        state = read_json(folder / "desktop_state.json")
        self.assertEqual(state["handoffs"]["clean"]["status"], "imported")
        self.assertFalse(Path(packet["path"]).exists())
        archived = json.loads((self.root / ".llm_jobs" / "archive" / Path(packet["path"]).name).read_text(encoding="utf-8"))
        self.assertEqual(archived["status"], "imported")
        meetings = self.service.meetings()["meetings"]
        self.assertEqual(len(meetings), 1)
        self.assertTrue(os.path.samefile(meetings[0]["id"], folder))

    def test_new_clean_job_can_import_outbox_after_cleaned_exists(self):
        folder = self.prepared()
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        first = self.service.handoff(str(folder), "test")
        first_text = body + "。第一版合成清洗"
        self.write_outbox(first, first_text)
        imported = self.service.import_job(str(folder))
        self.assertTrue(imported["meeting"]["cleaned"])
        self.assertEqual(imported["meeting"]["status"], "待檢查清洗稿")
        original = self.service.paths(folder)["cleaned"]
        self.assertEqual(original.read_text(encoding="utf-8"), first_text + "\n")

        with self.assertRaisesRegex(ValueError, "已結束"):
            self.service.import_job(str(folder))

        second = self.service.handoff(str(folder), "test")
        second_text = body + "。第二版合成清洗"
        self.write_outbox(second, second_text)
        again = self.service.import_job(str(folder))
        self.assertTrue(again["meeting"]["cleaned"])
        self.assertFalse(again["meeting"]["reviewed"])
        self.assertEqual(again["meeting"]["status"], "待檢查清洗稿")
        self.assertEqual(self.service.preview(str(folder), "cleaned")["text"], second_text + "\n")
        self.assertEqual(original.read_text(encoding="utf-8"), first_text + "\n")
        self.assertEqual(read_json(folder / "desktop_state.json")["quality"]["status"], "pending_review")

        local = self.home / "manual-cleaned.txt"
        local.write_text(body + "。本機合成清洗", encoding="utf-8")
        manual = self.service.import_cleaned(str(folder), str(local))
        self.assertEqual(manual["meeting"]["status"], "待檢查清洗稿")
        self.assertEqual(self.service.preview(str(folder), "cleaned")["text"], body + "。本機合成清洗")

    def test_profile_or_output_mismatch_does_not_publish_cleaned(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        note = self.notes / "test.md"
        note.write_text(note.read_text(encoding="utf-8") + "\nextra", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "提示詞"):
            self.service.import_job(str(folder))
        self.assertEqual(json.loads(Path(packet["path"]).read_text(encoding="utf-8"))["status"], "stale")
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["status"], "stale")
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())

    def test_outbox_result_cannot_point_outside_the_job_file(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        raw = self.service.paths(folder)["raw"]
        before = raw.read_bytes()
        item = job["segments"]["items"][0]
        result = {
            "schema_version": 1, "job_id": job["job_id"], "stage": "clean", "status": "done",
            "segments": [{"id": item["id"], "output_order": item["output_order"], "path": str(raw), "sha256": digest(raw)}],
        }
        Path(job["expected_output"]["result_path"]).write_text(json.dumps(result), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "outbox"):
            self.service.import_job(str(folder))
        self.assertEqual(raw.read_bytes(), before)
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())

    def test_short_or_failed_outbox_is_rejected(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        self.write_outbox(packet, "短摘要")
        with self.assertRaisesRegex(ValueError, "20%"):
            self.service.import_job(str(folder))
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["status"], "queued")

        self.write_outbox(packet, "仍然太短", status="failed", message="agent 無法完成")
        with self.assertRaisesRegex(ValueError, "無法完成"):
            self.service.import_job(str(folder))
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["status"], "failed")

    def test_new_clean_job_archives_the_previous_one(self):
        folder = self.prepared()
        first = self.service.handoff(str(folder), "test")
        second = self.service.handoff(str(folder), "test")
        self.assertFalse(Path(first["path"]).exists())
        self.assertFalse((self.root / ".llm_jobs" / "inbox" / Path(first["path"]).stem).exists())
        self.assertTrue((self.root / ".llm_jobs" / "archive" / Path(first["path"]).stem / "segments.json").is_file())
        archived = json.loads((self.root / ".llm_jobs" / "archive" / Path(first["path"]).name).read_text(encoding="utf-8"))
        self.assertEqual(archived["status"], "stale")
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["job_id"], second["job_id"])

    def test_unparsed_timeline_does_not_create_a_job(self):
        folder = self.prepared()
        self.service.paths(folder)["srt"].write_text("1", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "時間軸"):
            self.service.handoff(str(folder), "test")
        self.assertEqual(list((self.root / ".llm_jobs" / "inbox").glob("*.json")), [])

    def test_failed_segmentation_keeps_the_previous_job(self):
        folder = self.prepared()
        first = self.service.handoff(str(folder), "test")
        self.service.paths(folder)["srt"].write_text("1", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "時間軸"):
            self.service.handoff(str(folder), "test")
        self.assertTrue(Path(first["path"]).is_file())
        self.assertFalse((self.root / ".llm_jobs" / "archive" / Path(first["path"]).name).exists())
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["job_id"], first["job_id"])
        self.assertEqual(json.loads(Path(first["path"]).read_text(encoding="utf-8"))["status"], "queued")

    def test_malformed_previous_job_does_not_block_the_next(self):
        folder = self.prepared()
        first = self.service.handoff(str(folder), "test")
        Path(first["path"]).write_text("null", encoding="utf-8")
        second = self.service.handoff(str(folder), "test")
        self.assertTrue(Path(second["path"]).is_file())
        archived = self.root / ".llm_jobs" / "archive" / Path(first["path"]).name
        self.assertEqual(archived.read_text(encoding="utf-8"), "null")
        self.assertEqual(read_json(folder / "desktop_state.json")["handoffs"]["clean"]["job_id"], second["job_id"])

    def test_running_status_still_imports(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        job_path = Path(packet["path"])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        job["status"] = "running"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        self.write_outbox(packet, self.service.paths(folder)["prepared"].read_text(encoding="utf-8") + "。")
        imported = self.service.import_job(str(folder))
        self.assertTrue(imported["meeting"]["cleaned"])

    def test_tampered_segment_input_is_rejected(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8") + "。"
        self.write_outbox(packet, body)
        job_path = Path(packet["path"])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        other = self.root / "other-segment.txt"
        other.write_text("別的分段輸入\n", encoding="utf-8")
        job["segments"]["items"][0]["path"] = str(other)
        job["segments"]["items"][0]["sha256"] = digest(other)
        job_path.write_text(json.dumps(job), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已被改寫"):
            self.service.import_job(str(folder))
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())
        self.assertEqual(other.read_text(encoding="utf-8"), "別的分段輸入\n")

    def test_tampered_profile_and_transcript_metadata_is_rejected(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        self.write_outbox(packet, self.service.paths(folder)["prepared"].read_text(encoding="utf-8") + "。")
        job_path = Path(packet["path"])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        other_profile = self.notes / "other.md"
        other_profile.write_text("其他提示詞\n", encoding="utf-8")
        other_transcript = self.root / "other-transcript.txt"
        other_transcript.write_text("別的逐字稿\n", encoding="utf-8")
        live = self.service.paths(folder)["prepared"]
        job["profile"]["path"] = str(other_profile)
        job["profile"]["sha256"] = digest(other_profile)
        job["inputs"]["transcript"]["path"] = str(other_transcript)
        job["inputs"]["transcript"]["sha256"] = digest(live)
        job_path.write_text(json.dumps(job), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已被改寫"):
            self.service.import_job(str(folder))
        self.assertFalse(self.service.paths(folder)["cleaned"].exists())

    def test_notes_job_imports_draft_without_changing_cleaned(self):
        folder = self.prepared()
        self.assertEqual(self.service.preview(str(folder), "notes")["path"], "")
        self.assertFalse(self.service.row(folder)["notes"])
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.service.handoff(str(folder), "test")
        source = self.home / "clean.txt"
        source.write_text(body, encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        self.service.review(str(folder))
        packet = self.service.handoff(str(folder), "test", summary=True)
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        cleaned = self.service.paths(folder)["cleaned"]
        before = cleaned.read_bytes()
        clean_status = read_json(folder / "desktop_state.json")["handoffs"]["clean"]["status"]
        coverage_path = Path(job["expected_output"]["coverage_path"])
        draft_path = Path(job["expected_output"]["draft_path"])
        coverage_path.parent.mkdir(parents=True, exist_ok=True)
        coverage_path.write_text(json.dumps({"topics": [{
            "topic": "API", "source_span": "開頭", "classification": "progress",
            "evidence": body, "owner_evidence": "", "included_in": "進度", "uncertainty": "",
        }]}), encoding="utf-8")
        draft_path.write_text("# 會議記錄\n討論了 API。\n", encoding="utf-8")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(coverage_path), "sha256": digest(coverage_path)},
            "draft": {"path": str(draft_path), "sha256": digest(draft_path)},
            "notes_format": {"key": "wrong", "sha256": job["notes_format"]["sha256"]},
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "格式與工作不符"):
            self.service.import_notes(str(folder))
        result = read_json(Path(job["expected_output"]["result_path"]))
        result.pop("notes_format")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps(result), encoding="utf-8")
        imported = self.service.import_notes(str(folder))
        self.assertEqual(cleaned.read_bytes(), before)
        self.assertEqual(imported["meeting"]["status"], "已有會議記錄")
        self.assertIn("會議記錄已匯入", imported["meeting"]["next_step"])
        self.assertTrue(imported["meeting"]["reviewed"])
        self.assertTrue(imported["meeting"]["notes"])
        self.assertEqual(dispatch(self.service, {"action": "list"})["meetings"][0]["status"], "已有會議記錄")
        shown = dispatch(self.service, {"action": "preview", "folder": str(folder), "kind": "notes"})
        self.assertEqual(shown["text"], "# 會議記錄\n討論了 API。\n")
        self.assertEqual(shown["path"], imported["draft_path"])
        self.assertFalse(shown["editable"])

        self.assertIn("會議記錄", Path(imported["draft_path"]).read_text(encoding="utf-8"))
        state = read_json(folder / "desktop_state.json")
        self.assertEqual(state["handoffs"]["notes"]["status"], "imported")
        self.assertEqual(state["handoffs"]["clean"]["status"], clean_status)
        with self.assertRaisesRegex(ValueError, "已結束"):
            self.service.import_notes(str(folder))

        second = json.loads(Path(self.service.handoff(str(folder), "test", summary=True)["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.service.preview(str(folder), "notes")["path"], imported["draft_path"])
        second_draft = Path(second["expected_output"]["draft_path"])
        second_draft.parent.mkdir(parents=True, exist_ok=True)
        second_draft.write_text("# 另一份草稿\n", encoding="utf-8")
        Path(second["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": second["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(cleaned), "sha256": digest(cleaned)},
            "draft": {"path": str(second_draft), "sha256": digest(second_draft)},
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "outbox"):
            self.service.import_notes(str(folder))
        self.assertEqual(cleaned.read_bytes(), before)
        second_coverage = Path(second["expected_output"]["coverage_path"])
        second_coverage.write_text(Path(imported["coverage_path"]).read_text(encoding="utf-8"), encoding="utf-8")
        result_path = Path(second["expected_output"]["result_path"])
        second_result = json.loads(result_path.read_text(encoding="utf-8"))
        second_result["coverage"] = {"path": str(second_coverage), "sha256": digest(second_coverage)}
        result_path.write_text(json.dumps(second_result), encoding="utf-8")
        latest = self.service.import_notes(str(folder))
        self.assertEqual(self.service.preview(str(folder), "notes")["text"], "# 另一份草稿\n")
        self.assertEqual(self.service.preview(str(folder), "notes")["path"], latest["draft_path"])

    def test_legacy_notes_job_without_format_imports(self):
        folder = self.prepared()
        source = self.home / "clean.txt"
        source.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        self.service.review(str(folder))
        packet = self.service.handoff(str(folder), "test", summary=True)
        job_path = Path(packet["path"])
        job = read_json(job_path)
        job.pop("notes_format")
        job_path.write_text(json.dumps(job), encoding="utf-8")
        state_path = folder / "desktop_state.json"
        state = read_json(state_path)
        state["handoffs"]["notes"]["contract_sha256"] = contract_digest(job)
        state.pop("notes_format", None)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        coverage = Path(job["expected_output"]["coverage_path"])
        draft = Path(job["expected_output"]["draft_path"])
        coverage.parent.mkdir(parents=True, exist_ok=True)
        coverage.write_text(json.dumps({"topics": [{"topic": "測試議題", "source_span": "開頭", "classification": "progress", "evidence": "測試", "owner_evidence": "", "included_in": "進度", "uncertainty": ""}]}), encoding="utf-8")
        draft.write_text("# 會議記錄\n待確認。\n", encoding="utf-8")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(coverage), "sha256": digest(coverage)},
            "draft": {"path": str(draft), "sha256": digest(draft)},
        }), encoding="utf-8")
        self.assertTrue(Path(self.service.import_notes(str(folder))["draft_path"]).is_file())
    def test_notes_import_retries_after_partial_copy(self):
        folder = self.prepared()
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.service.handoff(str(folder), "test")
        source = self.home / "clean.txt"
        source.write_text(body, encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        self.service.review(str(folder))
        packet = self.service.handoff(str(folder), "test", summary=True)
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        coverage_path = Path(job["expected_output"]["coverage_path"])
        draft_path = Path(job["expected_output"]["draft_path"])
        coverage_path.parent.mkdir(parents=True, exist_ok=True)
        coverage_path.write_text(json.dumps({"topics": [{
            "topic": "API", "source_span": "開頭", "classification": "progress",
            "evidence": body, "owner_evidence": "", "included_in": "進度", "uncertainty": "",
        }]}), encoding="utf-8")
        draft_path.write_text("# 會議記錄\n討論了 API。\n", encoding="utf-8")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(coverage_path), "sha256": digest(coverage_path)},
            "draft": {"path": str(draft_path), "sha256": digest(draft_path)},
        }), encoding="utf-8")
        notes_dir = folder / "meeting_notes"
        notes_dir.mkdir()
        partial = notes_dir / f"{job['job_id']}-coverage.json"
        partial.write_bytes(coverage_path.read_bytes())
        imported = self.service.import_notes(str(folder))
        self.assertEqual(Path(imported["coverage_path"]).read_bytes(), coverage_path.read_bytes())
        self.assertIn("會議記錄", Path(imported["draft_path"]).read_text(encoding="utf-8"))

    def test_notes_import_does_not_replace_a_different_partial_file(self):
        folder = self.prepared()
        body = self.service.paths(folder)["prepared"].read_text(encoding="utf-8")
        self.service.handoff(str(folder), "test")
        source = self.home / "clean-other.txt"
        source.write_text(body, encoding="utf-8")
        self.service.import_cleaned(str(folder), str(source))
        self.service.review(str(folder))
        packet = self.service.handoff(str(folder), "test", summary=True)
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        draft_path = Path(job["expected_output"]["draft_path"])
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text("# 會議記錄\n另一份。\n", encoding="utf-8")
        coverage_path = Path(job["expected_output"]["coverage_path"])
        coverage_path.write_text(json.dumps({"topics": [{
            "topic": "API", "source_span": "開頭", "classification": "progress",
            "evidence": body, "owner_evidence": "", "included_in": "進度", "uncertainty": "",
        }]}), encoding="utf-8")
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "notes", "status": "done",
            "coverage": {"path": str(coverage_path), "sha256": digest(coverage_path)},
            "draft": {"path": str(draft_path), "sha256": digest(draft_path)},
        }), encoding="utf-8")
        partial = folder / "meeting_notes" / f"{job['job_id']}-coverage.json"
        partial.parent.mkdir()
        partial.write_text("不同的內容\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "內容不同"):
            self.service.import_notes(str(folder))
        self.assertEqual(partial.read_text(encoding="utf-8"), "不同的內容\n")
        self.assertFalse((folder / "meeting_notes" / f"{job['job_id']}-notes.md").exists())

    def test_malformed_job_or_result_json_is_rejected(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        job_path = Path(packet["path"])
        original = job_path.read_text(encoding="utf-8")
        job_path.write_text("null", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "格式"):
            self.service.import_job(str(folder))
        job_path.write_text(original, encoding="utf-8")
        job = json.loads(original)
        job["profile"] = ["not-an-object"]
        job_path.write_text(json.dumps(job), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "格式"):
            self.service.import_job(str(folder))
        job_path.write_text(original, encoding="utf-8")
        result_path = Path(job["expected_output"]["result_path"])
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text("[1, 2]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "格式"):
            self.service.import_job(str(folder))

    def test_long_timeline_merges_cores_without_context_markers(self):
        folder = self.prepared()
        raw = self.service.paths(folder)["raw"].read_bytes()
        srt = self.service.paths(folder)["srt"]
        srt.write_text(_timeline(68 * 60 * 1000), encoding="utf-8", newline="\n")
        packet = self.service.handoff(str(folder), "test")
        job = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        items = job["segments"]["items"]
        self.assertEqual(len(items), 7)
        self.assertIn("[前段上下文", Path(items[1]["path"]).read_text(encoding="utf-8"))
        bodies = [f"核心{item['output_order']} 保留問答與專有名詞 ProjectX。" for item in items]
        returned = []
        for item, body in zip(items, bodies):
            out = Path(item["outbox_path"])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(body, encoding="utf-8")
            returned.append({"id": item["id"], "output_order": item["output_order"], "path": str(out), "sha256": digest(out)})
        Path(job["expected_output"]["result_path"]).write_text(json.dumps({
            "schema_version": 1, "job_id": job["job_id"], "stage": "clean", "status": "done", "segments": returned,
        }), encoding="utf-8")
        self.service.import_job(str(folder))
        cleaned = self.service.paths(folder)["cleaned"].read_text(encoding="utf-8")
        self.assertEqual(cleaned, "\n\n".join(bodies) + "\n")
        self.assertNotIn("前段上下文", cleaned)
        self.assertEqual(self.service.paths(folder)["raw"].read_bytes(), raw)
        self.assertEqual(srt.read_bytes(), _timeline(68 * 60 * 1000).encode("utf-8"))

    def test_list_jobs_is_sorted_filtered_and_reports_read_only_state(self):
        folder = self.prepared()
        clean = self.service.handoff(str(folder), "test")
        clean_path = Path(clean["path"])
        result_path = Path(json.loads(clean_path.read_text(encoding="utf-8"))["expected_output"]["result_path"])
        result_path.write_text("{}", encoding="utf-8")
        cleaned = self.home / "clean-for-list.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        notes = self.service.review(str(folder))["notes_job"]
        notes_folder = folder

        listed = self.service.list_jobs()
        self.assertEqual([job["stage"] for job in listed["jobs"]], ["clean", "notes"])
        self.assertEqual(listed["jobs"][0]["location"], "inbox")
        self.assertTrue(listed["jobs"][0]["result_ready"])
        self.assertIn("input", listed["jobs"][0])
        self.assertIn("updated_at", listed["jobs"][0])
        self.assertFalse(listed["jobs"][0]["stale"])
        self.assertTrue(os.path.samefile(self.service.list_jobs(stage="notes")["jobs"][0]["meeting_dir"], notes_folder))
        self.assertEqual(self.service.list_jobs(status="queued")["jobs"][0]["status"], "queued")
        self.assertEqual(self.service.list_jobs(folder=str(folder))["jobs"][0]["stage"], "clean")
        self.assertEqual(self.service.list_jobs(stage="clean", status=["queued"], folder=str(folder))["jobs"][0]["job_id"], clean["job_id"])

        archive = self.root / ".llm_jobs" / "archive" / clean_path.name
        archive.parent.mkdir(exist_ok=True)
        archive.write_text(clean_path.read_text(encoding="utf-8"), encoding="utf-8")
        before = {path: digest(path) for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(len(self.service.list_jobs()["jobs"]), 2)
        self.assertEqual(len(self.service.list_jobs(include_archive=True)["jobs"]), 3)
        self.assertTrue(all(job["location"] == "archive" for job in self.service.list_jobs(include_archive=True)["jobs"]
                            if os.path.samefile(job["job_path"], archive)))
        self.assertEqual(before, {path: digest(path) for path in self.root.rglob("*") if path.is_file()})

    def test_list_jobs_sorts_created_at_and_job_id(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        source = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        inbox = self.root / ".llm_jobs" / "inbox"
        jobs = [("job-new", "2026-11-19T10:00:00+08:00"),
                ("job-old-b", "2026-11-19T09:00:00+08:00"),
                ("job-old-a", "2026-11-19T09:00:00+08:00")]
        for job_id, created_at in jobs:
            job = {**source, "job_id": job_id, "created_at": created_at}
            (inbox / f"{job_id}.json").write_text(json.dumps(job), encoding="utf-8")
        Path(packet["path"]).unlink()

        listed = self.service.list_jobs()
        self.assertEqual([job["job_id"] for job in listed["jobs"]], ["job-old-a", "job-old-b", "job-new"])

    def test_list_jobs_rejects_invalid_status_and_folder_values(self):
        folder = self.add()
        with self.assertRaisesRegex(ValueError, "status"):
            self.service.list_jobs(status="bogus")
        with self.assertRaisesRegex(ValueError, "status"):
            self.service.list_jobs(status=[])
        with self.assertRaisesRegex(ValueError, "會議資料夾"):
            self.service.list_jobs(folder=str(self.root / "missing"))
        outside = self.home / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(ValueError, "會議資料夾"):
            self.service.list_jobs(folder=str(outside))
        with self.assertRaisesRegex(ValueError, "folder"):
            self.service.list_jobs(folder=folder)

    def test_list_jobs_puts_missing_fields_non_object_and_bad_status_in_invalid(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        valid = json.loads(Path(packet["path"]).read_text(encoding="utf-8"))
        inbox = self.root / ".llm_jobs" / "inbox"
        (inbox / "missing.json").write_text(json.dumps({"job_id": "missing"}), encoding="utf-8")
        (inbox / "array.json").write_text("[]", encoding="utf-8")
        invalid_status = {**valid, "job_id": "invalid-status", "status": "bogus"}
        (inbox / "invalid-status.json").write_text(json.dumps(invalid_status), encoding="utf-8")

        result = self.service.list_jobs(stage="notes", status="queued", folder=str(folder))
        self.assertEqual(len(result["jobs"]), 0)
        self.assertEqual({Path(item["job_path"]).name for item in result["invalid"]},
                         {"missing.json", "array.json", "invalid-status.json"})

    def test_list_jobs_reports_transcript_and_srt_stale_reasons(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        paths = self.service.paths(folder)
        input_path = self.service.effective(folder)["input"]
        original_input = input_path.read_bytes()
        input_path.write_bytes(original_input + b" transcript changed")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == Path(packet["path"]).stem)
        self.assertEqual(row["stale_reasons"], ["transcript"])
        input_path.write_bytes(original_input)
        paths["srt"].write_text(paths["srt"].read_text(encoding="utf-8") + "\n", encoding="utf-8", newline="\n")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == Path(packet["path"]).stem)
        self.assertEqual(row["stale_reasons"], ["srt"])

    def test_list_jobs_reports_meeting_files_detail_and_missing_meeting_dir(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        job_path = Path(packet["path"])
        job = json.loads(job_path.read_text(encoding="utf-8"))
        state_path = folder / "desktop_state.json"
        original_state = state_path.read_bytes()
        state_path.write_text("[]", encoding="utf-8")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == job["job_id"])
        self.assertIn("meeting_files", row["stale_reasons"])
        self.assertTrue(row["stale_detail"])
        state_path.write_bytes(original_state)
        job["meeting_dir"] = str(self.root / "deleted-meeting")
        job_path.write_text(json.dumps(job), encoding="utf-8")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == job["job_id"])
        self.assertEqual(row["stale_reasons"], ["meeting_dir"])
        self.assertIsNone(row["stale_detail"])

    def test_list_jobs_result_ready_false_before_outbox_result_and_updated_at_has_local_offset(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == Path(packet["path"]).stem)
        self.assertFalse(row["result_ready"])
        self.assertEqual(
            datetime.fromisoformat(row["updated_at"]).utcoffset(),
            datetime.now().astimezone().utcoffset(),
        )
        result_path = Path(row["expected_output"]["result_path"])
        result_path.write_text("{}", encoding="utf-8")
        row = next(item for item in self.service.list_jobs()["jobs"] if item["job_id"] == Path(packet["path"]).stem)
        self.assertTrue(row["result_ready"])

    def test_atomic_settings_write_requests_lf_newlines(self):
        from src.desktop.service import atomic_json
        real_fdopen = os.fdopen
        seen = []
        def recording_fdopen(*args, **kwargs):
            seen.append(kwargs.get("newline"))
            return real_fdopen(*args, **kwargs)
        target = self.home / "desktop_settings.json"
        with patch("src.desktop.service.os.fdopen", side_effect=recording_fdopen):
            atomic_json(target, {"title": "繁體中文"})
        self.assertEqual(seen, ["\n"])
        self.assertNotIn(b"\r\n", target.read_bytes())

    def test_manual_srt_revision_uses_lf_bytes(self):
        from src.desktop.editing import store_revision
        folder = self.home / "meeting"
        folder.mkdir()
        source = folder / "sample.srt"
        source.write_bytes(b"1\r\n00:00:00,000 --> 00:00:01,000\r\ntext\r\n")
        state = {}
        revised = store_revision(folder, {"srt": source}, state, "srt",
                                 "1\n00:00:00,000 --> 00:00:01,000\n中文\n", "srt")
        self.assertEqual(revised.read_bytes(), "1\n00:00:00,000 --> 00:00:01,000\n中文\n".encode("utf-8"))

    def test_list_jobs_cli_is_read_only_and_uses_temporary_meeting_root(self):
        folder = self.prepared()
        packet = self.service.handoff(str(folder), "test")
        before_files = {path: digest(path) for path in self.root.rglob("*") if path.is_file()}
        before_tree = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        tmp_repo = self.home / "cli-repo"
        shutil.copytree(REPO / "src", tmp_repo / "src")
        shutil.copy2(REPO / "env_loader.py", tmp_repo / "env_loader.py")
        # CLI 的環境設定檢查也只使用暫存 fixture，不讀 repo 的私人設定。
        env_path = tmp_repo / ".env"
        env_path.write_text("THREADS=2\n", encoding="utf-8")
        env_before = env_path.read_bytes()
        (tmp_repo / ".local").mkdir()
        (tmp_repo / ".local" / "desktop_settings.json").write_text(
            json.dumps({"output_root": str(self.root)}), encoding="utf-8"
        )
        process = subprocess.run(
            [sys.executable, "-m", "src.desktop"], cwd=tmp_repo,
            input=json.dumps({"action": "list_jobs"}) + "\n", text=True,
            capture_output=True, env={**os.environ, "PYTHONPATH": str(tmp_repo),
                                      "WHISPER_SCRIPT_CONFIG_DIR": str(tmp_repo / ".local")}, check=False,
        )
        result_lines = [json.loads(line) for line in process.stdout.splitlines() if line]
        result = next(line for line in result_lines if line.get("type") == "result")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertTrue(result["ok"])
        self.assertEqual([job["job_id"] for job in result["jobs"]], [packet["job_id"]])
        self.assertTrue(os.path.samefile(result["root"], self.root))
        self.assertEqual(before_files, {path: digest(path) for path in self.root.rglob("*") if path.is_file()})
        self.assertEqual(before_tree, sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")))
        self.assertEqual(env_path.read_bytes(), env_before)

    def test_list_jobs_recomputes_clean_and_notes_stale_and_keeps_bad_files(self):
        folder = self.prepared()
        clean = self.service.handoff(str(folder), "test")
        cleaned = self.home / "clean-for-list.txt"
        cleaned.write_text(self.service.paths(folder)["prepared"].read_text(encoding="utf-8"), encoding="utf-8")
        self.service.import_cleaned(str(folder), str(cleaned))
        notes = self.service.review(str(folder))["notes_job"]
        notes_folder = folder
        notes_path = Path(notes["path"])
        self.edit(notes_folder, "cleaned", self.service.effective(notes_folder)["cleaned"].read_text(encoding="utf-8") + " 人工修訂。")
        (self.notes / "test.md").write_text("profile changed", encoding="utf-8")
        (self.root / ".llm_jobs" / "inbox" / "broken.json").write_text("[壞 JSON 物件]", encoding="utf-8")

        result = self.service.list_jobs()
        clean_row = next(item for item in result["jobs"] if item["job_id"] == clean["job_id"])
        notes_row = next(item for item in result["jobs"] if item["job_id"] == notes["job_id"])
        self.assertTrue(clean_row["stale"])
        self.assertIn("profile", clean_row["stale_reasons"])
        self.assertTrue(notes_row["stale"])
        self.assertIn("cleaned", notes_row["stale_reasons"])
        self.assertIsNone(notes_row["profile"])
        self.assertEqual(len(result["invalid"]), 1)
        self.assertIn("broken.json", result["invalid"][0]["job_path"])

    def test_list_jobs_validation_dispatch_and_missing_root_are_read_only(self):
        self.assertFalse((self.root / ".llm_jobs").exists())
        self.assertEqual(self.service.list_jobs(), {"jobs": [], "invalid": [], "root": str(self.service.root)})
        self.assertFalse((self.root / ".llm_jobs").exists())
        from src.desktop.service import dispatch
        self.assertEqual(dispatch(self.service, {"action": "list_jobs"})["jobs"], [])
        with self.assertRaisesRegex(ValueError, "stage"):
            self.service.list_jobs(stage="summary")
        with self.assertRaisesRegex(ValueError, "status"):
            self.service.list_jobs(status={"queued"})
        with self.assertRaisesRegex(ValueError, "include_archive"):
            self.service.list_jobs(include_archive="yes")


def _timeline(duration_ms: int, cue_ms: int = 30_000) -> str:
    blocks = []
    start = 0
    number = 1
    while start < duration_ms:
        end = min(start + cue_ms, duration_ms)
        blocks.append(f"{number}\n{_clock(start)} --> {_clock(end)}\n詞{number}")
        start = end
        number += 1
    return "\n\n".join(blocks) + "\n"


def _clock(value: int) -> str:
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


if __name__ == "__main__":
    unittest.main()

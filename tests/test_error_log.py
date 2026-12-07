"""Local log summaries retain failure reasons without subprocess output or credentials."""

import unittest

from src.common.error_log import exception_log_summary
from src.transcription.types import Stage, TranscriptionError


class ErrorLogTests(unittest.TestCase):
    def test_transcription_message_and_cause_exclude_diagnostic(self):
        exc = TranscriptionError(
            Stage.TRANSCRIBE, "模型讀取失敗", exit_code=7,
            cause=PermissionError("檔案被鎖住"), diagnostic="逐字稿秘密內容")
        summary = exception_log_summary(exc)
        self.assertIn("TranscriptionError: [transcribe] 模型讀取失敗", summary)
        self.assertIn("exit=7", summary)
        self.assertIn("cause=PermissionError: 檔案被鎖住", summary)
        self.assertNotIn("逐字稿秘密內容", summary)

    def test_secrets_newlines_and_length_are_filtered(self):
        exc = RuntimeError("失敗\n token=example-one api_key='example-two' Bearer example-three sk-example-four " + "長" * 600)
        summary = exception_log_summary(exc)
        self.assertEqual(len(summary), 500)
        self.assertEqual(summary.count("\n"), 0)
        self.assertIn("token=[已遮蔽]", summary)
        self.assertIn("api_key='[已遮蔽]", summary)
        self.assertIn("Bearer [已遮蔽]", summary)
        self.assertNotIn("example-one", summary)
        self.assertNotIn("example-two", summary)
        self.assertNotIn("example-three", summary)
        self.assertNotIn("example-four", summary)


if __name__ == "__main__":
    unittest.main()

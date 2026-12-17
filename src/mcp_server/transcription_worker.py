"""獨立背景轉錄程序。MCP stdio 結束後，這支程序仍繼續跑。"""
from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("用法：transcription_worker <job.json>", file=sys.stderr)
        return 2
    from src.mcp_server.transcription import run_transcription_job
    run_transcription_job(Path(args[0]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Detect long consecutive loops in completed whisper transcripts."""

from __future__ import annotations

import re
from dataclasses import dataclass


# Eight identical consecutive lines is well beyond ordinary short acknowledgments.
MIN_REPEAT_LINES = 8
_TIMING = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$")


@dataclass(frozen=True)
class RepetitionFinding:
    start_line: int
    repeat_lines: int
    total_lines: int
    start_ms: int | None
    estimated_loss_ratio: float


def _milliseconds(parts: tuple[str, ...]) -> int:
    hours, minutes, seconds, millis = map(int, parts)
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def _srt_times(srt: str) -> tuple[list[int], int | None]:
    starts: list[int] = []
    end: int | None = None
    for line in srt.splitlines():
        match = _TIMING.fullmatch(line.strip())
        if match:
            starts.append(_milliseconds(match.groups()[:4]))
            end = _milliseconds(match.groups()[4:])
    return starts, end


def detect_repetition(txt: str, srt: str | None = None) -> RepetitionFinding | None:
    """Return the longest qualifying run; line numbers count nonblank TXT lines."""
    lines = [" ".join(line.split()) for line in txt.splitlines() if line.strip()]
    if not lines:
        return None
    best_start, best_count = 0, 0
    start = 0
    for index in range(1, len(lines) + 1):
        if index < len(lines) and lines[index] == lines[start]:
            continue
        count = index - start
        if count >= MIN_REPEAT_LINES and count > best_count:
            best_start, best_count = start, count
        start = index
    if not best_count:
        return None
    starts, end = _srt_times(srt) if srt else ([], None)
    start_ms = starts[best_start] if len(starts) == len(lines) else None
    ratio = ((end - start_ms) / end if start_ms is not None and end and end > start_ms
             else best_count / len(lines))
    return RepetitionFinding(best_start + 1, best_count, len(lines), start_ms, round(ratio, 3))


def warning_message(finding: RepetitionFinding) -> str:
    if finding.start_ms is None:
        point = f"第 {finding.start_line} 行起"
    else:
        seconds = finding.start_ms // 1000
        point = f"{seconds // 60:02d}:{seconds % 60:02d} 之後"
    return (f"逐字稿從 {point}連續重複同一句，後段可能有內容沒轉出來。"
            "建議到「環境與設定」換另一個模型（例如 small／medium）再轉一次，或重聽錄音後段確認。")

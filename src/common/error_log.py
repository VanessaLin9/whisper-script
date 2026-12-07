"""Bounded exception summaries for the local Meeting Desk log."""

import re

_SECRET = re.compile(
    r"(?i)\b((?:api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token|token|password|secret)"
    r"\s*['\"]?\s*[:=]\s*['\"]?)[^\s,'\";}]+"
    r"|\b(Bearer\s+)[A-Za-z0-9._~+/=-]+"
    r"|\bsk-[A-Za-z0-9_-]+"
)


def _safe_text(value: object) -> str:
    single_line = " ".join(str(value).split())
    return _SECRET.sub(lambda match: (match.group(1) or match.group(2) or "") + "[已遮蔽]", single_line)


def exception_log_summary(exc: BaseException, limit: int = 500) -> str:
    """Include useful error text while excluding subprocess diagnostics."""
    from src.transcription.types import TranscriptionError

    if isinstance(exc, TranscriptionError):
        parts = [f"{type(exc).__name__}: [{exc.stage.value}] {_safe_text(exc.message)}"]
        if exc.exit_code is not None:
            parts.append(f"exit={exc.exit_code}")
        if exc.cause is not None:
            cause = exc.cause
            if isinstance(cause, TranscriptionError):
                parts.append(f"cause={exception_log_summary(cause, limit)}")
            else:
                parts.append(f"cause={type(cause).__name__}: {_safe_text(cause)}")
        summary = "; ".join(parts)
    else:
        summary = f"{type(exc).__name__}: {_safe_text(exc)}"
    return _safe_text(summary)[:limit]

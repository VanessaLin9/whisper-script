"""Injectable subprocess boundary for FFmpeg and whisper-cli."""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO

from src.common import CancellationToken, OperationCancelled
from src.platform_support import subprocess_window_flags

# Bound retained diagnostics so long-running whisper/ffmpeg jobs cannot grow
# unbounded in-process buffers. Interactive streaming still forwards live lines.
DEFAULT_DIAGNOSTIC_TAIL_CHARS = 16_384
DEFAULT_TERMINATE_WAIT_SECONDS = 2.0

logger = logging.getLogger(__name__)

ProcessFactory = Callable[..., subprocess.Popen]


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class SubprocessRunner(Protocol):
    def run(
        self,
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        cancellation: CancellationToken | None = None,
        cancel_stage: str = "transcribe",
        on_stderr: Callable[[str], None] | None = None,
    ) -> CommandResult:
        """Run a command and return captured output without raising on non-zero."""


def bounded_tail(text: str, *, max_chars: int = DEFAULT_DIAGNOSTIC_TAIL_CHARS) -> str:
    """Return the trailing portion of ``text`` capped at ``max_chars``."""
    if max_chars < 1:
        raise ValueError("max_chars must be >= 1")
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _escalate_terminate(
    proc: subprocess.Popen[str],
    *,
    wait_seconds: float,
    use_process_group: bool,
) -> int:
    """terminate → bounded wait → kill → reap. Returns final returncode."""
    if proc.poll() is not None:
        return proc.wait()

    def _signal_group_or_proc(sig: signal.Signals) -> None:
        try:
            if use_process_group and sys.platform != "win32":
                os.killpg(proc.pid, sig)
            elif sig == signal.SIGTERM:
                proc.terminate()
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        except OSError:
            logger.warning(
                "subprocess signal failed pid=%s sig=%s",
                proc.pid,
                sig.name,
                exc_info=True,
            )

    _signal_group_or_proc(signal.SIGTERM)
    logger.info("subprocess terminate requested pid=%s", proc.pid)
    try:
        returncode = proc.wait(timeout=wait_seconds)
        logger.info("subprocess terminated pid=%s returncode=%s", proc.pid, returncode)
        return returncode
    except subprocess.TimeoutExpired:
        logger.warning(
            "subprocess terminate timed out pid=%s; escalating to kill",
            proc.pid,
        )

    kill_signal = getattr(signal, "SIGKILL", None)
    if kill_signal is None:
        proc.kill()  # Windows 沒有 SIGKILL 常數，直接使用程序 API。
    else:
        _signal_group_or_proc(kill_signal)
    try:
        returncode = proc.wait(timeout=wait_seconds)
        logger.info("subprocess killed pid=%s returncode=%s", proc.pid, returncode)
        return returncode
    except subprocess.TimeoutExpired:
        logger.warning("subprocess kill wait timed out pid=%s", proc.pid)
        return proc.poll() if proc.poll() is not None else -9


def _run_cancellable_popen(
    command: Sequence[str],
    *,
    cwd: Path | None,
    cancellation: CancellationToken | None,
    cancel_stage: str,
    stream: bool,
    sink: TextIO,
    max_tail_chars: int,
    terminate_wait_seconds: float,
    process_factory: ProcessFactory,
    on_stderr: Callable[[str], None] | None = None,
) -> CommandResult:
    if cancellation is not None:
        cancellation.throw_if_cancelled(cancel_stage)

    popen_kwargs: dict[str, object] = {
        "args": list(command),
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    use_process_group = sys.platform != "win32"
    if use_process_group:
        popen_kwargs["start_new_session"] = True
    popen_kwargs.update(subprocess_window_flags())

    proc = process_factory(**popen_kwargs)
    assert proc.stdout is not None
    stderr_pipe = proc.stderr
    tail = _BoundedCharTail(max_tail_chars)
    stdout_tail = _BoundedCharTail(max_tail_chars)
    stdout_error: list[BaseException] = []
    unregister = None
    cancelled = False

    def _interrupt() -> None:
        nonlocal cancelled
        cancelled = True
        _escalate_terminate(
            proc,
            wait_seconds=terminate_wait_seconds,
            use_process_group=use_process_group,
        )

    if cancellation is not None:
        unregister = cancellation.register_interrupt(_interrupt)

    def drain_stdout() -> None:
        try:
            for chunk in iter(lambda: proc.stdout.read(4096), ""):
                if not stream:
                    stdout_tail.append(chunk)
        except (OSError, ValueError) as exc:
            if cancellation is None or not cancellation.is_cancelled():
                stdout_error.append(exc)

    stdout_thread = threading.Thread(target=drain_stdout, daemon=True)
    stdout_thread.start()

    try:
        assert stderr_pipe is not None
        try:
            for line in stderr_pipe:
                tail.append(line)
                if stream:
                    sink.write(line)
                    sink.flush()
                if on_stderr is not None:
                    try:
                        on_stderr(line)
                    except Exception:
                        logger.warning("無法解析轉錄進度，已略過。")
        except (OSError, ValueError) as exc:
            if cancellation is None or not cancellation.is_cancelled():
                raise
        returncode = proc.wait()
        stdout_thread.join(timeout=terminate_wait_seconds)
        if stdout_error:
            raise stdout_error[0]
        stderr_text = tail.text()

        if cancellation is not None:
            cancellation.throw_if_cancelled(cancel_stage)
        if cancelled or (cancellation is not None and cancellation.is_cancelled()):
            raise OperationCancelled(
                stage=cancel_stage,
                cleanup_detail=bounded_tail(stderr_text) or None,
            )
        return CommandResult(
            returncode=returncode,
            stdout="" if stream else stdout_tail.text(),
            stderr=stderr_text,
        )
    finally:
        if unregister is not None:
            unregister()
        if proc.poll() is None:
            _escalate_terminate(
                proc,
                wait_seconds=terminate_wait_seconds,
                use_process_group=use_process_group,
            )
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass
        if stderr_pipe is not None:
            try:
                stderr_pipe.close()
            except OSError:
                pass
        stdout_thread.join(timeout=terminate_wait_seconds)


class DefaultSubprocessRunner:
    """Capture stdout/stderr (automation). Supports optional cancellation via Popen."""

    def __init__(
        self,
        *,
        terminate_wait_seconds: float = DEFAULT_TERMINATE_WAIT_SECONDS,
        process_factory: ProcessFactory | None = None,
        max_tail_chars: int = DEFAULT_DIAGNOSTIC_TAIL_CHARS,
    ) -> None:
        self.terminate_wait_seconds = terminate_wait_seconds
        self._process_factory = process_factory or subprocess.Popen
        self.max_tail_chars = max_tail_chars

    def run(
        self,
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        cancellation: CancellationToken | None = None,
        cancel_stage: str = "transcribe",
        on_stderr: Callable[[str], None] | None = None,
    ) -> CommandResult:
        return _run_cancellable_popen(
            command,
            cwd=cwd,
            cancellation=cancellation,
            cancel_stage=cancel_stage,
            stream=False,
            sink=sys.stderr,
            max_tail_chars=self.max_tail_chars,
            terminate_wait_seconds=self.terminate_wait_seconds,
            process_factory=self._process_factory,
            on_stderr=on_stderr,
        )


class StreamingSubprocessRunner:
    """Forward child output live to a sink; retain only a bounded diagnostic tail."""

    def __init__(
        self,
        *,
        max_tail_chars: int = DEFAULT_DIAGNOSTIC_TAIL_CHARS,
        sink: TextIO | None = None,
        terminate_wait_seconds: float = DEFAULT_TERMINATE_WAIT_SECONDS,
        process_factory: ProcessFactory | None = None,
    ) -> None:
        if max_tail_chars < 1:
            raise ValueError("max_tail_chars must be >= 1")
        self.max_tail_chars = max_tail_chars
        self.sink = sink if sink is not None else sys.stderr
        self.terminate_wait_seconds = terminate_wait_seconds
        self._process_factory = process_factory or subprocess.Popen

    def run(
        self,
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        cancellation: CancellationToken | None = None,
        cancel_stage: str = "transcribe",
        on_stderr: Callable[[str], None] | None = None,
    ) -> CommandResult:
        return _run_cancellable_popen(
            command,
            cwd=cwd,
            cancellation=cancellation,
            cancel_stage=cancel_stage,
            stream=True,
            sink=self.sink,
            max_tail_chars=self.max_tail_chars,
            terminate_wait_seconds=self.terminate_wait_seconds,
            process_factory=self._process_factory,
            on_stderr=on_stderr,
        )


class _BoundedCharTail:
    """Rolling character buffer with a hard upper bound."""

    def __init__(self, max_chars: int) -> None:
        self._max_chars = max_chars
        self._chunks: deque[str] = deque()
        self._size = 0

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self._max_chars and self._chunks:
            oldest = self._chunks.popleft()
            overflow = self._size - self._max_chars
            if overflow >= len(oldest):
                self._size -= len(oldest)
                continue
            trimmed = oldest[overflow:]
            self._chunks.appendleft(trimmed)
            self._size -= overflow
            break

    def text(self) -> str:
        return "".join(self._chunks)

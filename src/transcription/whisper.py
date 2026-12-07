"""whisper-cli invocation for a single local audio file."""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

from src.common import CancellationToken, OperationCancelled
from src.common.error_log import exception_log_summary
from src.platform_support import data_dir, is_frozen, is_windows

from .subprocess_runner import DefaultSubprocessRunner, StreamingSubprocessRunner, SubprocessRunner, bounded_tail
from .types import ArtifactKind, Stage, TranscriptionError

logger = logging.getLogger(__name__)
_PROGRESS = re.compile(r"whisper_print_progress_callback:\s*progress\s*=\s*(\d{1,3})%")


def parse_whisper_progress(line: str) -> int | None:
    match = _PROGRESS.search(line)
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 <= value <= 100 else None
REPO = Path(__file__).resolve().parents[2]

# With no prompt, disable text history conditioning to keep a decoded segment
# from seeding a loop in later segments. whisper.cpp also gates the initial
# prompt on n_max_text_ctx > 0, so prompted runs must keep its default context
# and rely on the post-transcription repetition warning instead.
MAX_CONTEXT = 0
# Slightly above whisper.cpp's 2.40 default, so low-entropy loops trigger its
# temperature fallback sooner. Do not disable fallback.
ENTROPY_THRESHOLD = 2.8


def _ascii(value: str) -> bool:
    return value.isascii()


def _windows_short_path(path: Path) -> str | None:
    """Return an existing Windows 8.3 name, when the volume provides one."""
    import ctypes

    get_short = ctypes.windll.kernel32.GetShortPathNameW
    source = str(path.resolve())
    size = get_short(source, None, 0)
    if not size:
        return None
    buffer = ctypes.create_unicode_buffer(size)
    if not get_short(source, buffer, size):
        return None
    return buffer.value


def _stage_model(model_path: Path, work: Path) -> str:
    staged = work / "model.bin"
    try:
        os.link(model_path, staged)
        return staged.name
    except OSError:
        pass
    absolute = str(model_path.resolve())
    if _ascii(absolute):
        return absolute
    short = _windows_short_path(model_path)
    if short and _ascii(short):
        return short
    size = model_path.stat().st_size
    if shutil.disk_usage(work).free < size:
        raise TranscriptionError(
            Stage.TRANSCRIBE,
            "模型所在磁碟空間不足，無法建立轉錄暫存檔。請將模型資料夾移到純英文路徑。",
        )
    shutil.copyfile(model_path, staged)
    return staged.name


def _run_windows_whisper(
    *, whisper_cli: Path, model_path: Path, audio_path: Path,
    language: str, threads: int, output_base: Path,
    outputs: frozenset[ArtifactKind], runner: SubprocessRunner,
    cancellation: CancellationToken | None, prompt: str | None,
    on_stderr=None,
) -> None:
    if prompt and not _ascii(prompt):
        raise TranscriptionError(Stage.TRANSCRIBE, "Windows 版 whisper-cli 無法接收中文提示詞；請改用純英文提示詞。")
    work_root = data_dir(REPO) / "transcription"
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".whisper-work-", dir=work_root))
    published: list[Path] = []
    try:
        input_path = work / "input.wav"
        try:
            os.link(audio_path, input_path)
        except OSError:
            shutil.copyfile(audio_path, input_path)
        model_arg = _stage_model(model_path, work)
        command = build_whisper_command(
            whisper_cli=whisper_cli.resolve(), model_path=Path(model_arg),
            audio_path=Path("input.wav"), language=language, threads=threads,
            output_base=Path("out"), outputs=outputs, prompt=prompt,
        )
        if any(not _ascii(arg) for arg in command[1:]):
            raise TranscriptionError(Stage.TRANSCRIBE, "Windows 版 whisper-cli 的參數必須使用純英文路徑與文字。")
        _execute_whisper(command, runner, cancellation, cwd=work, on_stderr=on_stderr)
        if cancellation is not None:
            cancellation.throw_if_cancelled(Stage.TRANSCRIBE.value)
        for kind in sorted(outputs, key=lambda item: item.value):
            produced = work / f"out.{kind.value}"
            if produced.is_file():
                target = Path(f"{output_base}.{kind.value}")
                try:
                    os.link(produced, target)
                except OSError:
                    # Exclusive create also works when the workspace is on another volume.
                    created = False
                    try:
                        with produced.open("rb") as source, target.open("xb") as destination:
                            created = True
                            shutil.copyfileobj(source, destination)
                    except BaseException:
                        if created:
                            target.unlink(missing_ok=True)
                        raise
                published.append(target)
    except BaseException:
        for target in published:
            target.unlink(missing_ok=True)
        raise
    finally:
        try:
            shutil.rmtree(work)
        except OSError as exc:
            summary = exception_log_summary(exc)
            logger.warning("轉錄暫存清理失敗（%s）", summary)
            if is_frozen():
                logging.getLogger("meeting_desk.launch").warning(
                    "轉錄暫存清理失敗（%s）", summary)


def build_whisper_command(
    *,
    whisper_cli: Path,
    model_path: Path,
    audio_path: Path,
    language: str,
    threads: int,
    output_base: Path,
    outputs: frozenset[ArtifactKind],
    prompt: str | None = None,
) -> list[str]:
    command = [
        str(whisper_cli),
        "-m",
        str(model_path),
        "-f",
        str(audio_path),
        "--language",
        language,
        "--threads",
        str(threads),
        "--entropy-thold",
        str(ENTROPY_THRESHOLD),
        "-pp",
    ]
    # 空字串視為未設定；有提示詞時保留 whisper.cpp 預設的文字脈絡上限。
    if prompt:
        command.extend(["--prompt", prompt])
    else:
        command.extend(["--max-context", str(MAX_CONTEXT)])
    command.extend(["--output-file", str(output_base)])
    flag_map = {
        ArtifactKind.TXT: "--output-txt",
        ArtifactKind.SRT: "--output-srt",
        ArtifactKind.VTT: "--output-vtt",
        ArtifactKind.JSON: "--output-json",
    }
    for kind in sorted(outputs, key=lambda item: item.value):
        command.append(flag_map[kind])
    return command


def run_whisper(
    *,
    whisper_cli: Path,
    model_path: Path,
    audio_path: Path,
    language: str,
    threads: int,
    output_base: Path,
    outputs: frozenset[ArtifactKind],
    runner: SubprocessRunner,
    cancellation: CancellationToken | None = None,
    prompt: str | None = None,
    on_stderr=None,
) -> None:
    if is_windows():
        try:
            _run_windows_whisper(
                whisper_cli=whisper_cli, model_path=model_path, audio_path=audio_path,
                language=language, threads=threads, output_base=output_base,
                outputs=outputs, runner=runner, cancellation=cancellation, prompt=prompt,
                on_stderr=on_stderr,
            )
        except (OperationCancelled, TranscriptionError):
            raise
        except Exception as exc:
            raise TranscriptionError(Stage.TRANSCRIBE, "Windows 轉錄暫存檔處理失敗，請檢查磁碟空間與存取權限後重試。", cause=exc) from exc
        return
    command = build_whisper_command(
        whisper_cli=whisper_cli,
        model_path=model_path,
        audio_path=audio_path,
        language=language,
        threads=threads,
        output_base=output_base,
        outputs=outputs,
        prompt=prompt,
    )
    logger.info("transcribe stage starting: %s", output_base)
    _execute_whisper(command, runner, cancellation, on_stderr=on_stderr)


def _execute_whisper(
    command: list[str], runner: SubprocessRunner,
    cancellation: CancellationToken | None, *, cwd: Path | None = None, on_stderr=None,
) -> None:
    try:
        kwargs = {"cancellation": cancellation, "cancel_stage": Stage.TRANSCRIBE.value}
        if cwd is not None:
            kwargs["cwd"] = cwd
        if on_stderr is not None and isinstance(runner, (DefaultSubprocessRunner, StreamingSubprocessRunner)):
            kwargs["on_stderr"] = on_stderr
        result = runner.run(command, **kwargs)
    except OperationCancelled:
        raise
    except TranscriptionError:
        raise
    except Exception as exc:
        logger.error("whisper-cli failed to start: %s", exc)
        raise TranscriptionError(
            Stage.TRANSCRIBE,
            f"whisper-cli failed to start: {exc}",
            cause=exc,
        ) from exc
    if result.returncode != 0:
        diagnostic = bounded_tail(result.stderr.strip()) or None
        logger.error("whisper-cli failed exit=%s", result.returncode)
        raise TranscriptionError(
            Stage.TRANSCRIBE,
            "whisper-cli transcription failed",
            exit_code=result.returncode,
            diagnostic=diagnostic,
        )

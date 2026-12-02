"""whisper-cli invocation for a single local audio file."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from pathlib import Path

from src.common import CancellationToken, OperationCancelled
from src.platform_support import is_windows

from .subprocess_runner import SubprocessRunner, bounded_tail
from .types import ArtifactKind, Stage, TranscriptionError

logger = logging.getLogger(__name__)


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
) -> None:
    if prompt and not _ascii(prompt):
        raise TranscriptionError(Stage.TRANSCRIBE, "Windows 版 whisper-cli 無法接收中文提示詞；請改用純英文提示詞。")
    work = output_base.parent / f".whisper-work-{uuid.uuid4().hex}"
    work.mkdir()
    published: list[Path] = []
    try:
        input_path = work / "input.wav"
        try:
            os.link(audio_path, input_path)
        except OSError:
            shutil.copyfile(audio_path, input_path)
        model_arg = _stage_model(model_path, work)
        command = build_whisper_command(
            whisper_cli=Path("whisper-cli"), model_path=Path(model_arg),
            audio_path=Path("input.wav"), language=language, threads=threads,
            output_base=Path("out"), outputs=outputs, prompt=prompt,
        )
        if any(not _ascii(arg) for arg in command):
            raise TranscriptionError(Stage.TRANSCRIBE, "Windows 版 whisper-cli 的參數必須使用純英文路徑與文字。")
        _execute_whisper(command, runner, cancellation, cwd=work, executable=whisper_cli.resolve())
        if cancellation is not None:
            cancellation.throw_if_cancelled(Stage.TRANSCRIBE.value)
        for kind in sorted(outputs, key=lambda item: item.value):
            produced = work / f"out.{kind.value}"
            if produced.is_file():
                # Both paths are on the same volume. Linking publishes atomically
                # and fails if another process created the destination meanwhile.
                target = Path(f"{output_base}.{kind.value}")
                os.link(produced, target)
                published.append(target)
    except BaseException:
        for target in published:
            target.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(work)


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
    ]
    # 空字串視為未設定，省略 --prompt，維持無提示詞基線（PR #10）。
    if prompt:
        command.extend(["--prompt", prompt])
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
) -> None:
    if is_windows():
        try:
            _run_windows_whisper(
                whisper_cli=whisper_cli, model_path=model_path, audio_path=audio_path,
                language=language, threads=threads, output_base=output_base,
                outputs=outputs, runner=runner, cancellation=cancellation, prompt=prompt,
            )
        except (OperationCancelled, TranscriptionError):
            raise
        except Exception as exc:
            raise TranscriptionError(Stage.TRANSCRIBE, f"Windows 轉錄暫存檔處理失敗：{exc}", cause=exc) from exc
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
    _execute_whisper(command, runner, cancellation)


def _execute_whisper(
    command: list[str], runner: SubprocessRunner,
    cancellation: CancellationToken | None, *, cwd: Path | None = None,
    executable: Path | None = None,
) -> None:
    try:
        kwargs = {"cancellation": cancellation, "cancel_stage": Stage.TRANSCRIBE.value}
        if cwd is not None:
            kwargs["cwd"] = cwd
        if executable is not None:
            kwargs["executable"] = executable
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
        diagnostic = bounded_tail((result.stderr or result.stdout).strip()) or None
        logger.error(
            "whisper-cli failed exit=%s stderr=%s",
            result.returncode,
            diagnostic or "",
        )
        raise TranscriptionError(
            Stage.TRANSCRIBE,
            "whisper-cli transcription failed",
            exit_code=result.returncode,
            diagnostic=diagnostic,
        )

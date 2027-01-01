"""Orchestration for one local single-file transcription."""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from src.common import CancellationToken, OperationCancelled
from src.platform_support import default_transcription_backend_label, is_windows

from .artifacts import (
    assert_no_output_conflicts,
    assert_outputs_within_output_dir,
    normalized_audio_path,
    output_base,
    remove_paths,
    validate_requested_artifacts,
)
from .normalize import normalize_audio
from .repetition import detect_repetition, warning_message
from .subprocess_runner import DefaultSubprocessRunner, SubprocessRunner
from .types import (
    ArtifactKind,
    ProgressCallback,
    ProgressEvent,
    ProgressStatus,
    Stage,
    TranscribeRequest,
    TranscribeResult,
    TranscriptionError,
)
from .whisper import parse_whisper_progress, run_whisper

logger = logging.getLogger(__name__)
_gpu_warmed = False


def transcription_progress_snapshot(percent: int, elapsed_seconds: float, *, gpu: bool = False,
                                    first_gpu_use: bool = True) -> tuple[str, int | None]:
    """進度文字與 remaining_minutes 共用同一次計算（PR #58）。

    GPU 暖機、0%、100% 或未滿估計門檻時不回傳剩餘分鐘，避免畫面與文字各算一次。
    """
    detail = f"轉錄中 {percent}%"
    if gpu and first_gpu_use and (elapsed_seconds < 90 or percent < 50):
        return detail + "，準備中；第一次使用 GPU 約需 1 分鐘暖機", None
    remaining_minutes = None
    if 0 < percent < 100 and elapsed_seconds >= (30 if gpu else 1):
        remaining_minutes = math.ceil(elapsed_seconds * (100 - percent) / percent / 60)
        detail += f"，估計還要約 {remaining_minutes} 分鐘"
    return detail, remaining_minutes


def transcription_progress_detail(percent: int, elapsed_seconds: float, *, gpu: bool = False,
                                  first_gpu_use: bool = True) -> str:
    detail, _remaining_minutes = transcription_progress_snapshot(
        percent, elapsed_seconds, gpu=gpu, first_gpu_use=first_gpu_use)
    return detail


def _emit(
    callback: ProgressCallback | None,
    stage: Stage,
    status: ProgressStatus,
    detail: str | None = None,
    *,
    percent: int | None = None,
    remaining_minutes: int | None = None,
) -> None:
    if callback is None:
        return
    callback(ProgressEvent(
        stage=stage,
        status=status,
        detail=detail,
        percent=percent,
        remaining_minutes=remaining_minutes,
    ))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _source_fingerprint(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _throw_if_cancelled(
    cancellation: CancellationToken | None,
    stage: Stage,
) -> None:
    if cancellation is not None:
        cancellation.throw_if_cancelled(stage.value)


def transcribe(
    request: TranscribeRequest,
    *,
    runner: SubprocessRunner | None = None,
    on_progress: ProgressCallback | None = None,
    cancellation: CancellationToken | None = None,
) -> TranscribeResult:
    """Transcribe one local audio file.

    Success returns :class:`TranscribeResult`. Failure raises
    :class:`TranscriptionError` with a stage. Cancellation raises
    :class:`OperationCancelled`. The source audio file is never moved or
    deleted.
    """
    global _gpu_warmed
    active_runner = runner or DefaultSubprocessRunner()
    started_at = _utc_now()
    created_paths: list[Path] = []
    audio_path = request.audio_path.expanduser().resolve()
    source_fingerprint = None
    active_stage = Stage.VALIDATE_INPUT

    try:
        _throw_if_cancelled(cancellation, Stage.VALIDATE_INPUT)
        _emit(on_progress, Stage.VALIDATE_INPUT, ProgressStatus.STARTED)
        if not audio_path.is_file():
            raise TranscriptionError(
                Stage.VALIDATE_INPUT,
                f"Audio file not found: {audio_path}",
            )
        if not request.outputs:
            raise TranscriptionError(
                Stage.VALIDATE_INPUT,
                "At least one output artifact must be requested",
            )
        if not request.whisper_cli.expanduser().exists():
            raise TranscriptionError(
                Stage.VALIDATE_INPUT,
                f"whisper-cli not found: {request.whisper_cli}",
            )
        if not request.model_path.expanduser().is_file():
            raise TranscriptionError(
                Stage.VALIDATE_INPUT,
                f"Model file not found: {request.model_path}",
            )
        if request.threads < 1:
            raise TranscriptionError(
                Stage.VALIDATE_INPUT,
                f"threads must be >= 1, got {request.threads}",
            )
        assert_outputs_within_output_dir(request)
        request.output_dir.mkdir(parents=True, exist_ok=True)
        source_fingerprint = _source_fingerprint(audio_path)
        _emit(on_progress, Stage.VALIDATE_INPUT, ProgressStatus.FINISHED)

        active_stage = Stage.CHECK_OUTPUTS
        _throw_if_cancelled(cancellation, Stage.CHECK_OUTPUTS)
        _emit(on_progress, Stage.CHECK_OUTPUTS, ProgressStatus.STARTED)
        assert_no_output_conflicts(request)
        _emit(on_progress, Stage.CHECK_OUTPUTS, ProgressStatus.FINISHED)

        whisper_input = audio_path
        normalized_path: Path | None = None
        if request.normalize:
            active_stage = Stage.NORMALIZE
            _throw_if_cancelled(cancellation, Stage.NORMALIZE)
            _emit(on_progress, Stage.NORMALIZE, ProgressStatus.STARTED)
            target = normalized_audio_path(request)
            created_paths.append(target)
            normalized_path = normalize_audio(
                ffmpeg=request.ffmpeg,
                audio_path=audio_path,
                output_path=target,
                runner=active_runner,
                cancellation=cancellation,
            )
            whisper_input = normalized_path
            _throw_if_cancelled(cancellation, Stage.NORMALIZE)
            _emit(on_progress, Stage.NORMALIZE, ProgressStatus.FINISHED, str(normalized_path))
        else:
            logger.info("normalize skipped; using source audio for whisper-cli")

        active_stage = Stage.TRANSCRIBE
        _throw_if_cancelled(cancellation, Stage.TRANSCRIBE)
        _emit(on_progress, Stage.TRANSCRIBE, ProgressStatus.STARTED)
        if request.gpu_whisper_cli is not None and is_windows() and not _gpu_warmed:
            _emit(on_progress, Stage.TRANSCRIBE, ProgressStatus.PROGRESS,
                  "GPU 準備中；第一次使用約需 1 分鐘，請稍候")
        transcribe_started = time.monotonic()
        last_percent = -1
        cuda_seen = False
        backend = default_transcription_backend_label()
        cuda_log_seen = lambda line: False
        if request.gpu_whisper_cli is not None and is_windows():
            from src.cuda_accelerator import cuda_log_seen, disable_gpu_for_session, safe_gpu_diagnostic

        def whisper_stderr(line: str) -> None:
            nonlocal last_percent, cuda_seen
            if cuda_log_seen(line):
                cuda_seen = True
            percent = parse_whisper_progress(line)
            if percent is None or percent <= last_percent:
                return
            last_percent = percent
            elapsed = time.monotonic() - transcribe_started
            detail, remaining_minutes = transcription_progress_snapshot(
                percent, elapsed,
                gpu=request.gpu_whisper_cli is not None and is_windows(),
                first_gpu_use=not _gpu_warmed)
            _emit(on_progress, Stage.TRANSCRIBE, ProgressStatus.PROGRESS, detail,
                  percent=percent, remaining_minutes=remaining_minutes)
        base = output_base(request)
        if not is_windows():
            for kind in request.outputs:
                created_paths.append(Path(f"{base}.{kind.value}"))
        def attempt(cli: Path):
            run_whisper(
            whisper_cli=cli,
            model_path=request.model_path,
            audio_path=whisper_input,
            language=request.language,
            threads=request.threads,
            output_base=base,
            outputs=request.outputs,
            prompt=request.prompt,
            runner=active_runner,
            cancellation=cancellation,
            on_stderr=whisper_stderr,
            )
            return validate_requested_artifacts(request)
        if request.gpu_whisper_cli is not None and is_windows():
            try:
                attempt(request.gpu_whisper_cli)
                backend = "GPU（NVIDIA CUDA）" if cuda_seen else "CPU"
                if not cuda_seen:
                    logger.warning("GPU 執行檔未回報 CUDA backend；本次結果標為 CPU。")
            except OperationCancelled:
                raise
            except (TranscriptionError, OSError, ValueError) as exc:
                logger.warning("GPU 轉錄失敗，改用 CPU；exit=%s backend=%s system=%s",
                               getattr(exc, "exit_code", None), cuda_seen,
                               safe_gpu_diagnostic(getattr(exc, "diagnostic", None)))
                disable_gpu_for_session()
                remove_paths([Path(f"{base}.{kind.value}") for kind in request.outputs])
                _emit(on_progress, Stage.TRANSCRIBE, ProgressStatus.PROGRESS, "GPU 失敗，正在改用 CPU 轉錄")
                attempt(request.whisper_cli)
                backend = "GPU 失敗，已改用 CPU 完成"
        else:
            attempt(request.whisper_cli)
        if is_windows():
            for kind in request.outputs:
                created_paths.append(Path(f"{base}.{kind.value}"))
        _throw_if_cancelled(cancellation, Stage.TRANSCRIBE)
        _emit(on_progress, Stage.TRANSCRIBE, ProgressStatus.FINISHED)

        active_stage = Stage.VALIDATE_ARTIFACTS
        _throw_if_cancelled(cancellation, Stage.VALIDATE_ARTIFACTS)
        _emit(on_progress, Stage.VALIDATE_ARTIFACTS, ProgressStatus.STARTED)
        artifacts = validate_requested_artifacts(request)
        _emit(on_progress, Stage.VALIDATE_ARTIFACTS, ProgressStatus.FINISHED)

        warnings: tuple[dict, ...] = ()
        if ArtifactKind.TXT in artifacts:
            finding = detect_repetition(
                artifacts[ArtifactKind.TXT].read_text(encoding="utf-8"),
                artifacts[ArtifactKind.SRT].read_text(encoding="utf-8")
                if ArtifactKind.SRT in artifacts else None,
            )
            if finding:
                warning = {"code": "repetition", "start_line": finding.start_line,
                           "start_ms": finding.start_ms, "repeat_lines": finding.repeat_lines,
                           "total_lines": finding.total_lines,
                           "estimated_loss_ratio": finding.estimated_loss_ratio,
                           "message": warning_message(finding)}
                warnings = (warning,)
                logger.warning("transcription repetition start_line=%d repeat_lines=%d total_lines=%d estimated_loss_ratio=%.3f",
                               finding.start_line, finding.repeat_lines, finding.total_lines, finding.estimated_loss_ratio)

        if request.normalize and not request.keep_normalized and normalized_path is not None:
            active_stage = Stage.CLEANUP
            _emit(on_progress, Stage.CLEANUP, ProgressStatus.STARTED)
            remove_paths([normalized_path])
            if normalized_path in created_paths:
                created_paths.remove(normalized_path)
            normalized_path = None
            _emit(on_progress, Stage.CLEANUP, ProgressStatus.FINISHED)

        if source_fingerprint != _source_fingerprint(audio_path):
            raise TranscriptionError(
                Stage.VALIDATE_ARTIFACTS,
                f"Source audio was modified during transcription: {audio_path}",
            )

        # Commit only after every success invariant has passed. Later cancel is a
        # no-op for these artifacts; failure cleanup above still removes them.
        created_paths = [
            path
            for path in created_paths
            if path.resolve() not in {item.resolve() for item in artifacts.values()}
        ]
        result = TranscribeResult(
            raw_audio_path=audio_path,
            normalized_audio_path=normalized_path,
            artifacts=artifacts,
            model=request.model,
            language=request.language,
            started_at=started_at,
            finished_at=_utc_now(),
            output_dir=request.output_dir,
            stem=request.stem,
            warnings=warnings,
            backend=backend,
        )
        if backend == "GPU（NVIDIA CUDA）":
            _gpu_warmed = True
        return result
    except OperationCancelled as exc:
        stage = Stage(exc.stage) if exc.stage in {item.value for item in Stage} else active_stage
        _emit(on_progress, stage, ProgressStatus.CANCELLED, exc.message)
        # Preserve source audio; drop only this attempt's partial outputs.
        removable = [path for path in created_paths if path.resolve() != audio_path]
        remove_paths(removable)
        if stage.value != exc.stage:
            raise OperationCancelled(
                stage=stage.value,
                message=exc.message,
                cleanup_detail=exc.cleanup_detail,
                cause=exc.cause,
            ) from exc
        raise
    except TranscriptionError as exc:
        _emit(on_progress, exc.stage, ProgressStatus.FAILED, exc.message)
        removable = [path for path in created_paths if path.resolve() != audio_path]
        remove_paths(removable)
        raise
    except Exception as exc:  # pragma: no cover - defensive boundary
        _emit(on_progress, active_stage, ProgressStatus.FAILED, str(exc))
        removable = [path for path in created_paths if path.resolve() != audio_path]
        remove_paths(removable)
        raise TranscriptionError(
            active_stage,
            f"Unexpected transcription failure: {exc}",
            cause=exc,
        ) from exc

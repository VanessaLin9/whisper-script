"""Non-interactive CLI entry for the local transcription core.

Shell wrappers and automation call this module; it does not prompt, copy to
the clipboard, or open Finder.
"""

from __future__ import annotations

import argparse
import sys

from src.platform_support import safe_console
from pathlib import Path

from src.output_manager import default_outputs_arg

from .core import transcribe
from .subprocess_runner import StreamingSubprocessRunner
from .types import (
    ArtifactKind,
    ProgressEvent,
    ProgressStatus,
    Stage,
    TranscribeRequest,
    TranscriptionError,
)


def _parse_outputs(raw: str) -> frozenset[ArtifactKind]:
    kinds: set[ArtifactKind] = set()
    for part in raw.split(","):
        token = part.strip().lower()
        if not token:
            continue
        try:
            kinds.add(ArtifactKind(token))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"Unsupported output artifact: {token!r}"
            ) from exc
    if not kinds:
        raise argparse.ArgumentTypeError("At least one output artifact is required")
    return frozenset(kinds)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one local single-file transcription via the reusable core",
    )
    parser.add_argument("--audio", required=True, type=Path, help="Local audio file path")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--stem", required=True, help="Single filename component for outputs")
    parser.add_argument(
        "--artifact-basename",
        default=None,
        help=(
            "Optional whisper output basename (single filename component). "
            "Default: <stem>_transcription"
        ),
    )
    parser.add_argument("--language", required=True)
    parser.add_argument("--model", required=True, help="Model name for metadata (e.g. small)")
    parser.add_argument("--model-path", required=True, type=Path)
    parser.add_argument("--whisper-cli", required=True, type=Path)
    parser.add_argument("--threads", required=True, type=int)
    parser.add_argument(
        "--prompt",
        default=None,
        help="Optional short initial prompt passed to whisper.cpp (not a full transcript)",
    )
    parser.add_argument(
        "--outputs",
        default=default_outputs_arg(),
        type=_parse_outputs,
        help="Comma-separated artifacts: txt,srt,vtt,json (default: txt,srt,json)",
    )
    parser.add_argument("--ffmpeg", type=Path, default=Path("ffmpeg"))
    parser.add_argument(
        "--normalize",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--keep-normalized",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--quiet-progress",
        action="store_true",
        help="Do not print stage progress to stderr",
    )
    parser.add_argument(
        "--stream-subprocess",
        action="store_true",
        help=(
            "Stream child ffmpeg/whisper output to stderr with a bounded "
            "diagnostic tail (for interactive shell wrappers)"
        ),
    )
    return parser


def _progress_printer(event: ProgressEvent) -> None:
    detail = f" ({event.detail})" if event.detail else ""
    print(f"[core:{event.stage.value}] {event.status.value}{detail}", file=sys.stderr)


def request_from_args(args: argparse.Namespace) -> TranscribeRequest:
    return TranscribeRequest(
        audio_path=args.audio,
        language=args.language,
        model=args.model,
        model_path=args.model_path,
        whisper_cli=args.whisper_cli,
        threads=args.threads,
        output_dir=args.output_dir,
        stem=args.stem,
        outputs=args.outputs,
        normalize=args.normalize,
        keep_normalized=args.keep_normalized,
        ffmpeg=args.ffmpeg,
        artifact_basename=args.artifact_basename,
        prompt=args.prompt,
    )


def main(argv: list[str] | None = None) -> int:
    safe_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    request = request_from_args(args)
    on_progress = None if args.quiet_progress else _progress_printer
    runner = StreamingSubprocessRunner() if args.stream_subprocess else None

    try:
        result = transcribe(request, runner=runner, on_progress=on_progress)
    except TranscriptionError as exc:
        print(f"[!] Transcription failed at stage={exc.stage.value}: {exc.message}", file=sys.stderr)
        if exc.exit_code is not None:
            print(f"    subprocess exit: {exc.exit_code}", file=sys.stderr)
        if exc.diagnostic:
            print("    --- subprocess diagnostic (tail) ---", file=sys.stderr)
            print(exc.diagnostic, file=sys.stderr)
        return 1

    print(f"[*] Transcription OK: {result.output_dir}")
    for kind in sorted(result.artifacts, key=lambda item: item.value):
        print(f"    {kind.value}: {result.artifacts[kind]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Portable local subprocess fixture for the Windows offline tests."""

import os
import sys
from pathlib import Path


def main() -> int:
    tool, *args = sys.argv[1:]
    if tool == "ffprobe":
        joined = " ".join(args)
        print("12.345" if "format=duration" in joined else
              '{"format":{"tags":{}}}' if "creation_time" in joined else '{}')
        return 0
    if tool == "ffmpeg":
        if os.getenv("FAIL_FFMPEG") == "1":
            print("fake ffmpeg failure", file=sys.stderr)
            return 1
        if "-version" in args:
            print("fake ffmpeg")
            return 0
        output = Path(args[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"RIFF....WAVEfmt fake audio\n")
        return 0
    if tool == "whisper-cli":
        audio = Path(args[args.index("-f") + 1])
        output = Path(args[args.index("--output-file") + 1])
        if os.getenv("FAIL_WHISPER") == "1":
            print("simulated whisper-cli failure", file=sys.stderr)
            return 1
        if audio.name in os.getenv("FAIL_SEGMENTS", "").split():
            print(f"simulated failure for {audio.name}", file=sys.stderr)
            return 1
        output.parent.mkdir(parents=True, exist_ok=True)
        suffixes = [suffix for flag, suffix in (("--output-txt", ".txt"),
                    ("--output-srt", ".srt"), ("--output-vtt", ".vtt"),
                    ("--output-json", ".json")) if flag in args]
        if not suffixes:
            suffixes = [".txt", ".srt"]
        contents = {".txt": f"transcript for {audio.name}\n",
                    ".srt": "1\n00:00:00,000 --> 00:00:02,000\ntranscript line\n",
                    ".vtt": "WEBVTT\n", ".json": "{}\n"}
        for suffix in suffixes:
            Path(str(output) + suffix).write_text(contents[suffix], encoding="utf-8", newline="\n")
        return 0
    raise ValueError(tool)


if __name__ == "__main__":
    raise SystemExit(main())

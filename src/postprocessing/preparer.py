"""Deterministic, semantics-free transcript preparation for a later LLM pass."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from src.platform_support import safe_console


_CJK_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_CJK_LANGUAGES = {"zh", "ja", "ko", "yue", "wuu", "nan"}
_PACK_CJK = "pack fragments into bounded paragraphs with Chinese commas"
_PACK_LATIN = "pack fragments into bounded paragraphs with spaces"


@dataclass(frozen=True)
class PreparationStats:
    input_fragments: int
    output_fragments: int
    blank_lines_removed: int
    adjacent_duplicates_removed: int
    paragraph_count: int


def _normalized_fragment(raw: str) -> str:
    return re.sub(r"[ \t]+", " ", raw.strip())


def _cjk_count(text: str) -> int:
    return len(_CJK_CHAR.findall(text))


def _latin_count(text: str) -> int:
    return sum(1 for char in text if ("A" <= char <= "Z") or ("a" <= char <= "z"))


def uses_cjk_packing(text: str, language: str | None = None) -> bool:
    """Choose Chinese comma packing from detected language and/or script."""
    lang = (language or "").strip().lower()
    cjk = _cjk_count(text)
    latin = _latin_count(text)
    if lang in _CJK_LANGUAGES:
        return True
    if lang and lang != "auto":
        # A non-CJK language still packs as CJK when the transcript is
        # overwhelmingly Chinese, Japanese, or Korean (mis-detected audio).
        return cjk > 0 and cjk >= max(latin, 1)
    if cjk == 0:
        return False
    # Auto / unknown: Chinese sentences with English tech terms stay CJK.
    return cjk >= latin or cjk >= 8


def packing_rule(text: str, language: str | None = None) -> str:
    return _PACK_CJK if uses_cjk_packing(text, language) else _PACK_LATIN


def _join_fragments(fragments: list[str], *, cjk: bool) -> str:
    if cjk:
        return "，".join(fragments)
    return " ".join(fragments)


def prepare_transcript(
    text: str,
    *,
    paragraph_chars: int = 240,
    language: str | None = None,
) -> tuple[str, PreparationStats]:
    """Prepare ASR fragments without making terminology or semantic decisions.

    The transformation is deliberately narrow: trim whitespace, remove blank lines,
    collapse only adjacent exact duplicates, and pack fragments into bounded
    paragraphs. Fragment text is otherwise preserved verbatim. CJK transcripts
    join fragments with Chinese commas; English and other non-CJK transcripts
    join with spaces so existing sentence punctuation stays intact.
    """
    if paragraph_chars < 40:
        raise ValueError("paragraph_chars must be at least 40")

    raw_lines = text.splitlines()
    fragments: list[str] = []
    blank_lines_removed = 0
    adjacent_duplicates_removed = 0

    for raw in raw_lines:
        fragment = _normalized_fragment(raw)
        if not fragment:
            blank_lines_removed += 1
            continue
        if fragments and fragment == fragments[-1]:
            adjacent_duplicates_removed += 1
            continue
        fragments.append(fragment)

    cjk = uses_cjk_packing("\n".join(fragments), language)
    paragraphs: list[str] = []
    current: list[str] = []
    current_size = 0
    for fragment in fragments:
        added_size = len(fragment) + (1 if current else 0)
        if current and current_size + added_size > paragraph_chars:
            paragraphs.append(_join_fragments(current, cjk=cjk))
            current = []
            current_size = 0
        current.append(fragment)
        current_size += len(fragment) + (1 if len(current) > 1 else 0)
    if current:
        paragraphs.append(_join_fragments(current, cjk=cjk))

    prepared = "\n\n".join(paragraphs)
    if prepared:
        prepared += "\n"

    stats = PreparationStats(
        input_fragments=sum(1 for line in raw_lines if line.strip()),
        output_fragments=len(fragments),
        blank_lines_removed=blank_lines_removed,
        adjacent_duplicates_removed=adjacent_duplicates_removed,
        paragraph_count=len(paragraphs),
    )
    return prepared, stats


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare_file(
    source: Path,
    output: Path,
    *,
    paragraph_chars: int = 240,
    force: bool = False,
    language: str | None = None,
) -> tuple[Path, Path, PreparationStats]:
    source = source.resolve()
    output = output.resolve()
    manifest = output.with_suffix(output.suffix + ".manifest.json")

    if not source.is_file():
        raise FileNotFoundError(f"Source transcript not found: {source}")
    if source == output:
        raise ValueError("Output must not overwrite the source transcript")
    if not force and (output.exists() or manifest.exists()):
        raise FileExistsError(f"Output or manifest already exists: {output}")

    source_text = source.read_text(encoding="utf-8")
    prepared, stats = prepare_transcript(
        source_text, paragraph_chars=paragraph_chars, language=language
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(prepared, encoding="utf-8", newline="\n")

    payload = {
        "source": str(source),
        "output": str(output),
        "source_sha256": _sha256(source),
        "output_sha256": _sha256(output),
        "paragraph_chars": paragraph_chars,
        "language": language,
        "packing": "cjk" if uses_cjk_packing(source_text, language) else "latin",
        "transformations": [
            "trim leading and trailing whitespace",
            "collapse internal spaces and tabs",
            "remove blank lines",
            "remove adjacent exact duplicate fragments",
            packing_rule(source_text, language),
        ],
        "stats": asdict(stats),
    }
    manifest.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return output, manifest, stats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare a raw TXT transcript for a later LLM cleaning pass"
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("--paragraph-chars", type=int, default=240)
    parser.add_argument("--language", help="Detected or selected transcript language, e.g. en or zh")
    parser.add_argument("--force", action="store_true")
    return parser


def main() -> None:
    safe_console()
    args = build_parser().parse_args()
    output = args.output or args.input.with_name(f"{args.input.stem}_prepared.txt")
    prepared, manifest, stats = prepare_file(
        args.input,
        output,
        paragraph_chars=args.paragraph_chars,
        force=args.force,
        language=args.language,
    )
    print(f"Prepared transcript: {prepared}")
    print(f"Manifest: {manifest}")
    print(
        "Fragments: "
        f"{stats.input_fragments} -> {stats.output_fragments}; "
        f"adjacent duplicates removed: {stats.adjacent_duplicates_removed}"
    )


if __name__ == "__main__":
    main()

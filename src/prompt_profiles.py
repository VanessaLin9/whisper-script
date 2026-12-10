"""Load prompt-profile metadata from private local notes.

The prompt bodies themselves are intentionally kept outside git.  This module
only needs their small YAML-like front matter to build the interactive choice
list and to record which local note was selected in pipeline state.
"""

from __future__ import annotations

import os
from pathlib import Path

from src.platform_support import data_dir, is_frozen


BUILTIN_PROFILE_KEY = "builtin-proofread"
BUILTIN_PROFILE_PATH = Path(__file__).with_name("builtin_proofread.md")

DEFAULT_PROMPT_PROFILES: dict[str, dict[str, str]] = {
    BUILTIN_PROFILE_KEY: {
        "label": "不用提示詞／只順一次（內建校字）",
        "source": "builtin",
        "local_path": str(BUILTIN_PROFILE_PATH),
    },
    "new": {
        "label": "尚未建立（只產生待補提示詞的 state）",
        "source": "not-registered",
    },
}


def default_prompt_notes_dir() -> Path:
    """Return the private prompt-note directory for this checkout."""
    configured = None if is_frozen() else os.getenv("PROMPT_NOTES_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    return data_dir(Path(__file__).resolve().parents[1]) / "prompt_notes"


def _front_matter(text: str) -> dict[str, str]:
    """Parse the intentionally small ``key: value`` front matter contract."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()
    return values


def load_prompt_profiles(notes_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """只從本機筆記載入提示詞；通用的未建立選項保留給 pipeline。"""
    directory = (notes_dir or default_prompt_notes_dir()).expanduser().resolve()
    profiles = {key: dict(value) for key, value in DEFAULT_PROMPT_PROFILES.items()}
    if not directory.is_dir():
        return profiles

    for path in sorted(directory.glob("*.md")):
        try:
            with path.open(encoding="utf-8") as handle:
                metadata = {}
                if handle.readline(4096).strip() == "---":
                    lines = ["---\n"]
                    for _ in range(64):
                        line = handle.readline(4096)
                        if not line:
                            break
                        lines.append(line)
                        if line.strip() == "---":
                            metadata = _front_matter("".join(lines))
                            break
        except OSError:
            continue
        key = metadata.get("key", path.stem).strip()
        if not key:
            continue
        label = metadata.get("title") or metadata.get("label") or key
        source = metadata.get("source") or metadata.get("page_id") or "local"
        if key in DEFAULT_PROMPT_PROFILES:
            continue
        profiles[key] = {
            "label": label,
            "title": label,
            "source": source,
            "local_path": str(path),
        }
    return profiles


PROMPT_PROFILES = load_prompt_profiles()

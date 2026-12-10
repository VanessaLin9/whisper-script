"""Meeting-note structures, separate from optional background prompts."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from src.desktop.jobs import file_sha256
from src.platform_support import config_dir

BUILTINS = {
    "auto": ("讓 agent 依內容自己整理", "依內容判斷會議類型，整理決議、待辦、進度、阻礙與未解問題。"),
    "standup": ("站會／工作日誌", "依人或主題整理進度、下一步與阻礙。"),
    "decision": ("討論與決策", "整理討論選項、決議、理由與後續行動。"),
    "interview": ("諮詢訪談", "整理問題、回答、觀察與待釐清事項。"),
    "one-on-one": ("一對一", "整理近況、回饋、共識與後續行動。"),
}
BUILTIN_DIR = Path(__file__).resolve().parent
_KEY = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def custom_dir() -> Path:
    return config_dir(Path(__file__).resolve().parents[2]) / "notes_formats"


def validate_key(key: str) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key) or key in BUILTINS or key.lower() in _RESERVED:
        raise ValueError("格式代號只能用小寫英文字母、數字與連字號，且不可與內建格式重名。")
    return key


def _custom_path(key: str) -> Path:
    path = custom_dir() / f"{validate_key(key)}.md"
    if path.is_symlink():
        raise ValueError("格式檔案不可為捷徑。")
    return path


def list_formats() -> list[dict]:
    formats = []
    for key, (label, description) in BUILTINS.items():
        formats.append({"key": key, "label": label, "description": description,
                        "built_in": True, "path": str(BUILTIN_DIR / f"{key}.md")})
    directory = custom_dir()
    if directory.is_dir():
        for path in sorted(directory.glob("*.md")):
            if path.is_symlink():
                continue
            try:
                validate_key(path.stem)
                content = path.read_text(encoding="utf-8")
                label, _, body = content.partition("\n")
                label = label.removeprefix("# ").strip()
                if not label or not body.strip():
                    continue
                formats.append({"key": path.stem, "label": label, "description": body.strip(),
                                "built_in": False, "path": str(path)})
            except (OSError, UnicodeError, ValueError):
                continue
    return formats


def resolve_format(key: str | None) -> dict:
    selected = key or "auto"
    for item in list_formats():
        if item["key"] == selected:
            path = Path(item["path"])
            return {**item, "sha256": file_sha256(path)}
    raise ValueError("找不到選擇的會議記錄格式，請重新選擇。")


def save_format(key: str, label: str, description: str) -> dict:
    path = _custom_path(key)
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 80 or "\n" in label:
        raise ValueError("請輸入 1 至 80 字的格式名稱。")
    if not isinstance(description, str) or not description.strip() or len(description) > 20000:
        raise ValueError("請輸入格式說明。")
    directory = custom_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("格式資料夾不可為捷徑。")
    fd, temporary = tempfile.mkstemp(prefix=".notes-format-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"# {label.strip()}\n\n{description.strip()}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return resolve_format(key)


def delete_format(key: str) -> dict:
    path = _custom_path(key)
    if not path.is_file():
        raise ValueError("找不到這份自訂格式。")
    path.unlink()
    return {"key": key, "deleted": True}

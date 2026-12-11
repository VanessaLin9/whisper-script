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


def _format_body(path: str) -> str:
    content = Path(path).read_text(encoding="utf-8")
    first_line, separator, remainder = content.partition("\n")
    return (remainder if separator and first_line.startswith("# ") else content).strip()


def available_key(value: str | None, *, exclude: str | None = None) -> str:
    """Turn user text into a safe, unused ASCII key."""
    stem = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:64].rstrip("-")
    occupied = {item["key"] for item in list_formats() if item["key"] != exclude}
    directory = custom_dir()
    if directory.is_dir():
        occupied.update(path.stem for path in directory.glob("*.md") if path.stem != exclude)
    if not stem or not re.search(r"[a-z]", stem) or stem in _RESERVED or (re.fullmatch(r"format-[0-9]+", stem) and stem in occupied):
        number = 1
        while f"format-{number}" in occupied:
            number += 1
        return f"format-{number}"
    candidate = stem
    number = 2
    while candidate in occupied or candidate in BUILTINS or candidate in _RESERVED:
        suffix = f"-{number}"
        candidate = stem[:64 - len(suffix)].rstrip("-") + suffix
        number += 1
    return candidate


def suggest_format(selected: str | None = None, *, mode: str = "create", edit_key: str | None = None) -> dict:
    if mode not in {"create", "update"}:
        raise ValueError("模式只能是 create 或 update。")
    if mode == "update":
        item = resolve_format(edit_key)
        if item["built_in"]:
            raise ValueError("只能編輯自訂格式。")
        return {"name": item["label"], "key": item["key"], "description": item["description"]}
    used = {item["label"] for item in list_formats()}
    name = "我的格式"
    number = 2
    while name in used:
        name = f"我的格式 {number}"
        number += 1
    item = resolve_format(selected)
    description = ("## 決議\n記錄明確達成的共識與理由。\n\n## 待辦與負責人\n記錄事項、明示的負責人與期限。"
                   "\n\n## 進度與阻礙\n記錄已完成、下一步與遇到的問題。\n\n## 待確認\n記錄尚未解決的問題。"
                   "\n\n只根據清洗稿中有證據的內容撰寫；未明示的負責人、期限或結論標為待確認，不可編造。") if item["key"] == "auto" else _format_body(item["path"])
    return {"name": name, "key": available_key(name), "description": description}


def save_format(key: str | None, label: str, description: str, *, mode: str | None = None,
                original_key: str | None = None) -> dict:
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 80 or "\n" in label:
        raise ValueError("請輸入 1 至 80 字的格式名稱。")
    if not isinstance(description, str) or not description.strip() or len(description) > 20000:
        raise ValueError("請輸入格式說明。")
    if mode not in {None, "create", "update"}:
        raise ValueError("模式只能是 create 或 update。")
    if mode == "update":
        old = _custom_path(original_key or key or "")
        if not old.is_file():
            raise ValueError("找不到這份自訂格式。")
        original_key = old.stem
    elif original_key:
        raise ValueError("只有更新格式時可指定原代號。")
    candidate = available_key(key or (original_key if mode == "update" else label),
                              exclude=original_key if mode == "update" else None)
    if mode is None and key and _KEY.fullmatch(key) and key not in BUILTINS and _custom_path(key).is_file():
        candidate = key  # Existing callers may update the same custom format.
    path = _custom_path(candidate)
    directory = custom_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("格式資料夾不可為捷徑。")
    replacing = (mode == "update" and path == old) or (mode is None and path.is_file())
    if replacing:
        fd, temporary = tempfile.mkstemp(prefix=".notes-format-", dir=directory)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        temporary = str(path)
    written = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"# {label.strip()}\n\n{description.strip()}\n")
            stream.flush()
            os.fsync(stream.fileno())
        if replacing:
            os.replace(temporary, path)
        if mode == "update" and path != old:
            old.unlink()
        written = True
    finally:
        if temporary != str(path) or not written:
            Path(temporary).unlink(missing_ok=True)
    return resolve_format(candidate)


def delete_format(key: str) -> dict:
    path = _custom_path(key)
    if not path.is_file():
        raise ValueError("找不到這份自訂格式。")
    path.unlink()
    return {"key": key, "deleted": True}

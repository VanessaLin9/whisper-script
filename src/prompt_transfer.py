"""提示詞的本機搬移與範本；不連網、不處理同步設定。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import unicodedata
import zipfile
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from src.platform_support import file_lock
from src.prompt_profiles import DEFAULT_PROMPT_PROFILES, _front_matter, load_prompt_profiles

MAX_FILES = 200
MAX_FILE_SIZE = 256 * 1024
MAX_TOTAL_SIZE = 8 * 1024 * 1024
MAX_KEY_LENGTH = 64
SYNC_FIELDS = {"source", "page_id", "synced_at"}
RESERVED = {"new", "con", "prn", "aux", "nul", *[f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)]}
SENSITIVE = {
    "Notion 連結或頁面 ID": re.compile(r"https?://(?:[\w-]+\.)?notion\.(?:so|site)(?:/[^\s<>]*)?|(?<![\da-fA-F])[\da-fA-F]{32}(?![\da-fA-F])|(?<![\da-fA-F])[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}(?![\da-fA-F])", re.I),
    "疑似金鑰或 token": re.compile(r"\b(?:ntn_|secret_|sk-|ghp_|github_pat_|xox[a-z]?[-_]|AKIA)[A-Za-z0-9_-]+|\bBearer\s+\S+|-----BEGIN [^-\r\n]*PRIVATE KEY-----|\b(?:api[_-]?key|token|password)\s*[:=]\s*[^\s,;]+", re.I),
    "本機絕對路徑": re.compile(r"(?<!\w)(?:/Users/|/home/|~/|[A-Za-z]:\\Users\\)[^\s<>\"']+"),
}
TEMPLATE = """---
key: my-prompt
title: 我的清洗提示詞（請編輯）
---
請清洗以下逐字稿，並依需要修改這份指示：
- 保留原始談話順序、問答、修正、不同意與不確定之處，以及範例、日期、數字、專有名詞和技術推理；不刪除內容。
- 修正明顯的辨識錯字、斷句和標點，移除不影響語意的口語贅詞。
- 不要把幾段對話濃縮或概括成一段，不要加摘要、決議或待辦標題，不要自行加入未提及的資訊，也不要猜測講者姓名。
- 專有名詞分四級處理：
  - 已確認：統一修正。
  - 高度可能：詞彙表和上下文都支持時才修正。
  - 未確認：保留原音，並標「[待確認：疑似 XXX]」。
  - 無法還原：標「[內容不清，需回聽]」。
- 專有名詞詞彙表：請在此補充你常用的名稱與正確寫法。
- 清洗後若比原文縮短超過約 20%，請停下來重新對照原文，補回被省略的內容；不要為了湊長度而補寫。
- 依語意分段；只輸出清洗後的繁體中文逐字稿。
"""


def absolute_path(value: str | Path) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("請提供本機絕對路徑。")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("請使用本機絕對路徑。")
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _friendly_io(operation):
    @wraps(operation)
    def run(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            raise ValueError("無法讀寫提示詞檔案，請確認路徑、權限及磁碟空間後重試。") from exc
    return run


def _warnings(data: bytes) -> list[dict]:
    text = data.decode("utf-8")
    return [{"category": category, "count": len(pattern.findall(text))}
            for category, pattern in SENSITIVE.items() if pattern.search(text)]


def _safe_label(value: str) -> str:
    return "（已遮蔽敏感名稱）" if SENSITIVE["疑似金鑰或 token"].search(value) else value


def _key_identity(key: str) -> str:
    return unicodedata.normalize("NFC", key).casefold()


def _validate_key(key: str) -> None:
    normalized = unicodedata.normalize("NFC", key)
    if (not 1 <= len(normalized) <= MAX_KEY_LENGTH or normalized[0].isspace()
            or normalized[-1].isspace() or normalized[0] == "." or normalized[-1] == "."
            or ".." in normalized or any(not (char == "-" or char == "_" or char.isspace()
                                              and unicodedata.category(char) == "Zs"
                                              or unicodedata.category(char)[0] in "LN")
                                       for char in normalized)):
        raise ValueError("key 僅可用文字、數字、空白、底線或連字號，長度 1–64，且不可有開頭或結尾空白、句點。")
    if _key_identity(key) in RESERVED:
        raise ValueError("key 不可為系統保留檔名。")


def _parse(data: bytes, *, filename: str | None = None) -> tuple[str, dict, list[str], int]:
    if len(data) > MAX_FILE_SIZE:
        raise ValueError("單檔不可超過 256 KB。")
    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("檔案必須是 UTF-8。") from exc
    lines = text.splitlines(keepends=True)
    end = next((i for i in range(1, min(len(lines), 65)) if lines[i].strip() == "---"), None)
    if not lines or lines[0].strip() != "---" or end is None:
        if filename is None:
            raise ValueError("必須有完整的 front matter（最多 64 行）。")
        metadata, end = {"key": Path(filename).stem}, -1
    else:
        metadata = _front_matter("".join(lines[:end + 1]))
    raw_key = next((line.split(":", 1)[1].removeprefix(" ").rstrip("\r\n")
                    for line in reversed(lines[1:end]) if ":" in line and line.split(":", 1)[0].strip() == "key"), None) if end >= 0 else None
    key = raw_key if raw_key is not None else metadata.get("key", Path(filename).stem if filename else "")
    _validate_key(key)
    metadata["key"] = key
    return text, metadata, lines, end


def _sanitize(data: bytes, *, imported=False, key=None, filename=None) -> tuple[bytes, dict]:
    _, metadata, lines, end = _parse(data, filename=filename)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    header = [lines[0]] if end >= 0 else [f"---{newline}", f"key: {key or metadata['key']}{newline}", f"title: {metadata['key']}{newline}"]
    if end >= 0 and not any(line.split(":", 1)[0].strip() == "key" for line in lines[1:end]):
        header.append(f"key: {key or metadata['key']}{newline}")
    for line in (lines[1:end] if end >= 0 else []):
        field = line.split(":", 1)[0].strip() if ":" in line else None
        if field in SYNC_FIELDS:
            continue
        if field == "key" and key is not None:
            header.append(f"key: {key}{newline}")
        else:
            header.append(line)
    if imported:
        header.append(f"source: imported{newline}")
    result = ("".join(header + (lines[end:] if end >= 0 else [f"---{newline}"] + lines))).encode("utf-8")
    _parse(result)  # 新增來源欄位後仍須符合大小與 front matter 上限。
    return result, metadata


def _flat_name(name: str) -> bool:
    return bool(name and name not in {".", ".."} and "/" not in name and "\\" not in name
                and not PureWindowsPath(name).drive and "\0" not in name)


def _read_bounded(stream) -> bytes:
    data = stream.read(MAX_FILE_SIZE + 1)
    if len(data) > MAX_FILE_SIZE:
        raise ValueError("單檔不可超過 256 KB。")
    return data


def _entries(source: Path) -> list[dict]:
    """只讀扁平檔案，不解壓路徑；每筆錯誤保留供預覽。"""
    if source.is_symlink():
        raise ValueError("來源不可為符號連結。")
    entries = []
    total = 0

    def add(name, size, linked, reader):
        nonlocal total
        if len(entries) >= MAX_FILES + 1:
            raise ValueError("檔案數量過多（最多 200 份提示詞與一份 manifest）。")
        total += size
        if total > MAX_TOTAL_SIZE:
            raise ValueError("來源總量不可超過 8 MB。")
        item = {"file": name, "data": b"", "reason": ""}
        try:
            if not _flat_name(name):
                raise ValueError("只接受扁平檔名，不可包含絕對路徑或子目錄。")
            if linked:
                raise ValueError("不可匯入符號連結或非一般檔案。")
            if size > MAX_FILE_SIZE:
                raise ValueError("單檔不可超過 256 KB。")
            item["data"] = reader()
        except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
            item["reason"] = str(exc) if isinstance(exc, ValueError) else "無法讀取檔案，請檢查權限或檔案內容。"
        entries.append(item)

    if source.is_dir():
        for path in sorted(source.iterdir()):
            if path.suffix != ".md" and path.name != "manifest.json":
                continue
            info = path.lstat()
            def read(path=path):
                with path.open("rb") as stream:
                    return _read_bounded(stream)
            add(path.name, info.st_size, not stat.S_ISREG(info.st_mode), read)
    else:
        if not source.is_file():
            raise ValueError("來源必須是 zip 檔或資料夾。")
        if source.stat().st_size > MAX_TOTAL_SIZE + MAX_FILE_SIZE:
            raise ValueError("zip 檔案過大，請確認來源總量不超過 8 MB。")
        try:
            with zipfile.ZipFile(source) as archive:
                if len(archive.infolist()) > MAX_FILES + 1:
                    raise ValueError("檔案數量過多（最多 201 個項目）。")
                for info in archive.infolist():
                    mode = info.external_attr >> 16
                    def read(info=info):
                        with archive.open(info) as stream:
                            return _read_bounded(stream)
                    add(info.filename, info.file_size,
                        info.is_dir() or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG), read)
        except (OSError, zipfile.BadZipFile) as exc:
            raise ValueError("無法讀取提示詞 zip。") from exc
    if sum(item["file"] != "manifest.json" for item in entries) > MAX_FILES:
        raise ValueError("提示詞最多 200 份。")
    return entries


def _manifest_errors(entries: list[dict]) -> dict[str, str]:
    manifests = [item for item in entries if item["file"] == "manifest.json"]
    if not manifests:
        return {}
    try:
        if len(manifests) != 1 or manifests[0]["reason"]:
            raise ValueError()
        value = json.loads(manifests[0]["data"].decode("utf-8"))
        if not isinstance(value, dict) or type(value.get("format_version")) is not int or value["format_version"] != 1:
            raise ValueError()
        files = value["files"]
        if not isinstance(files, list):
            raise ValueError()
        hashes = {}
        for entry in files:
            name, sha = entry["name"], entry["sha256"]
            if not _flat_name(name) or not name.endswith(".md") or name in hashes or not re.fullmatch(r"[a-f0-9]{64}", sha):
                raise ValueError()
            hashes[name] = sha
        actual = [item for item in entries if item["file"] != "manifest.json"]
        if set(hashes) != {item["file"] for item in actual}:
            raise ValueError()
        return {item["file"]: "manifest sha256 不符。" for item in actual if _sha(item["data"]) != hashes[item["file"]]}
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        return {item["file"]: "manifest 格式或檔案清單無效。" for item in entries}


def _occupied(directory: Path) -> set[str]:
    # 也保留舊格式的檔名，避免覆蓋尚未補 front matter 的筆記。
    keys = {_key_identity(path.stem) for path in directory.glob("*.md")}
    for path in directory.glob("*.md"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                _, metadata, _, _ = _parse(_read_bounded(stream))
            keys.add(_key_identity(metadata["key"]))
        except (ValueError, OSError):
            continue
    return keys


def _next_key(key: str, occupied: set[str]) -> str:
    index = 2
    candidate = key
    while _key_identity(candidate) in occupied:
        suffix = f"-{index}"
        candidate = unicodedata.normalize("NFC", key)[:MAX_KEY_LENGTH - len(suffix)] + suffix
        index += 1
    return candidate


def _replace_new(temporary: str, path: Path) -> None:
    """以獨佔建立保留新檔名，再原子替換；不依賴檔案系統的硬連結。"""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError as exc:
        raise ValueError("目標檔案已存在，不會覆蓋。") from exc
    os.close(fd)
    try:
        os.replace(temporary, path)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def _publish(path: Path, data: bytes) -> None:
    """先寫完整暫存檔，再以獨佔保留的新檔名原子替換。"""
    fd, temporary = tempfile.mkstemp(prefix=".prompt-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_new(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@_friendly_io
def export_prompts(directory: Path, destination: str | Path, *, dry_run=True, on_warning="all", preview_token=None) -> dict:
    destination = absolute_path(destination)
    if type(dry_run) is not bool or on_warning not in ("all", "exclude"):
        raise ValueError("dry_run 必須為布林值；on_warning 請選 all 或 exclude。")
    if destination.exists() or destination.is_symlink():
        raise ValueError("目標檔案已存在，不會覆蓋。")
    if not destination.parent.is_dir():
        raise ValueError("匯出位置的資料夾不存在，請先建立資料夾或選擇其他位置。")
    entries = _entries(directory) if directory.exists() else []
    files, skipped, names, warnings = [], [], set(), []
    for item in entries:
        if item["file"] == "manifest.json":
            continue
        try:
            if item["reason"]:
                raise ValueError(item["reason"])
            data, metadata = _sanitize(item["data"], filename=item["file"])
            name = metadata["key"] + ".md"
            if _key_identity(name) in names:
                raise ValueError("key 重複。")
            names.add(_key_identity(name))
            matches = _warnings(data)
            if matches:
                warnings.append({"key": _safe_label(metadata["key"]),
                                 "title": _safe_label(metadata.get("title") or metadata.get("label") or metadata["key"]),
                                 "categories": matches})
            if not matches or on_warning == "all":
                files.append((name, data))
        except ValueError as exc:
            skipped.append({"file": item["file"], "reason": str(exc)})
    fingerprint = {"directory": str(directory.absolute()), "destination": str(destination),
                   "on_warning": on_warning,
                   "entries": [(e["file"], _sha(e["data"]), e["reason"]) for e in entries],
                   "files": [(name, _sha(data)) for name, data in files], "skipped": skipped}
    token = _sha(json.dumps(fingerprint, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    result = {"destination": str(destination), "count": len(files), "skipped": skipped,
              "warnings": warnings, "dry_run": dry_run, "preview_token": token}
    if dry_run:
        return result
    if preview_token != token:
        raise ValueError("請先預覽；提示詞內容或匯出選項已改變時，請重新預覽。")
    manifest = {"format_version": 1, "exported_at": datetime.now(timezone.utc).isoformat(),
                "files": [{"name": name, "sha256": _sha(data)} for name, data in files]}
    # zip 也先完成暫存，再以不可覆蓋的原子發布交付。
    fd, temporary = tempfile.mkstemp(prefix=".prompt-export-", dir=destination.parent)
    try:
        with os.fdopen(fd, "w+b") as stream:
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, data in files:
                    archive.writestr(name, data)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        current = _entries(directory) if directory.exists() else []
        if [(e["file"], _sha(e["data"]), e["reason"]) for e in current] != fingerprint["entries"]:
            raise ValueError("提示詞內容已改變，請重新預覽。")
        _replace_new(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return result


@_friendly_io
def import_prompts(directory: Path, source: str | Path, *, dry_run=True, on_conflict="skip", preview_token=None) -> dict:
    source = absolute_path(source)
    if type(dry_run) is not bool or on_conflict not in ("skip", "rename"):
        raise ValueError("dry_run 必須為布林值；on_conflict 請選 skip 或 rename。")
    entries = _entries(source)
    errors = _manifest_errors(entries)
    occupied = _occupied(directory)
    items, planned, seen = [], [], set()
    for entry in entries:
        name = entry["file"]
        if name == "manifest.json":
            continue
        item = {"file": name, "key": "", "title": "", "status": "invalid", "reason": ""}
        try:
            if entry["reason"] or errors.get(name):
                raise ValueError(entry["reason"] or errors[name])
            if not name.endswith(".md") or _key_identity(name) in seen:
                raise ValueError("只接受不重複的 .md 檔案。")
            _validate_key(name[:-3])
            seen.add(_key_identity(name))
            data, metadata = _sanitize(entry["data"], imported=True, filename=name)
            key = metadata["key"]
            item.update(key=key, title=metadata.get("title") or metadata.get("label") or key)
            conflict = _key_identity(key) in occupied
            item.update(status="conflict" if conflict else "new", reason="key 或檔名已存在。" if conflict else "")
            target_key = _next_key(key, occupied) if on_conflict == "rename" else key
            item["target_key"] = target_key
            if not conflict or on_conflict == "rename":
                data, _ = _sanitize(entry["data"], imported=True, key=target_key if conflict else None, filename=name)
                planned.append((target_key + ".md", data))
                occupied.add(_key_identity(target_key))
        except ValueError as exc:
            item["reason"] = str(exc)
        items.append(item)
    # 指紋包含來源原始 bytes、目的地與實際計畫；預覽不需寫入任何狀態。
    fingerprint = {"source": str(source), "directory": str(directory.absolute()), "on_conflict": on_conflict,
                   "entries": [(e["file"], _sha(e["data"]), e["reason"]) for e in entries],
                   "items": items, "planned": [(name, _sha(data)) for name, data in planned]}
    token = _sha(json.dumps(fingerprint, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    result = {"items": items, "counts": {status: sum(i["status"] == status for i in items) for status in ("new", "conflict", "invalid")},
              "dry_run": dry_run, "preview_token": token, "imported": [], "planned_count": len(planned)}
    if dry_run:
        return result
    if preview_token != token:
        raise ValueError("請先預覽；來源、衝突選項或目錄內容已改變時，請重新預覽。")
    if planned:
        directory.mkdir(parents=True, exist_ok=True)
        with file_lock(directory / ".prompt-transfer.lock"):
            # 鎖內再確認目的地 key，避免另一個匯入工作剛寫入同名 key。
            if any(_key_identity(Path(name).stem) in _occupied(directory) for name, _ in planned):
                raise ValueError("提示詞目錄內容已改變，請重新預覽。")
            for name, data in planned:
                _publish(directory / name, data)
                result["imported"].append(Path(name).stem)
    return result


@_friendly_io
def prompts_info(directory: Path) -> dict:
    if directory.exists() and not directory.is_dir():
        raise ValueError("提示詞目錄不是資料夾，請檢查設定後重試。")
    return {"path": str(directory), "count": len(load_prompt_profiles(directory)) - len(DEFAULT_PROMPT_PROFILES)}


@_friendly_io
def create_prompt_template(directory: Path) -> dict:
    if directory.exists() and not directory.is_dir():
        raise ValueError("提示詞目錄不是資料夾，請檢查設定後重試。")
    directory.mkdir(parents=True, exist_ok=True)
    with file_lock(directory / ".prompt-transfer.lock"):
        key = _next_key("my-prompt", _occupied(directory))
        title = "我的清洗提示詞（請編輯）" if key == "my-prompt" else f"我的清洗提示詞 {key.removeprefix('my-prompt-')}（請編輯）"
        template = TEMPLATE.replace("title: 我的清洗提示詞（請編輯）", f"title: {title}", 1)
        data, _ = _sanitize(template.encode("utf-8"), key=key)
        path = directory / (key + ".md")
        _publish(path, data)
    return {"key": key, "path": str(path), "title": title}

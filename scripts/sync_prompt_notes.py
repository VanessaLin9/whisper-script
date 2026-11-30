#!/usr/bin/env python3
"""將本機清單指定的提示詞頁面同步到不追蹤的筆記目錄。

使用前請設定 ``NOTION_TOKEN`` 環境變數；權杖不接受命令列參數，也不會寫入筆記。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.platform_support import config_dir, data_dir


DEFAULT_API_VERSION = "2022-06-28"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = config_dir(REPO_ROOT) / "prompt_sources.json"
DEFAULT_OUTPUT_DIR = data_dir(REPO_ROOT) / "prompt_notes"
UUID_RE = re.compile(
    r"(?P<uuid>(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{8}(?:-[0-9a-f]{4}){2}-[0-9a-f]{16}))$",
    re.IGNORECASE,
)


class NotionSyncError(RuntimeError):
    """A user-actionable Notion sync failure."""


def _api_page_id(value: str) -> str:
    """Accept a Notion slug-like ID such as ``whisper-<uuid>``."""
    match = UUID_RE.search(value.strip())
    return match.group("uuid") if match else value.strip()


def _request_json(
    url: str,
    *,
    token: str,
    api_version: str,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Notion-Version": api_version,
            "Content-Type": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise NotionSyncError(
            f"Notion API 回傳 HTTP {exc.code}: {detail[:500]}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise NotionSyncError(f"無法讀取 Notion API： {exc}") from exc
    if not isinstance(payload, dict):
        raise NotionSyncError("Notion API 回傳非預期格式")
    return payload


def _plain_text(rich_text: list[dict[str, Any]]) -> str:
    return "".join(
        str(item.get("plain_text", item.get("text", {}).get("content", "")))
        for item in rich_text
    )


def _page_title(page: dict[str, Any]) -> str:
    for property_value in page.get("properties", {}).values():
        if property_value.get("type") == "title":
            return _plain_text(property_value.get("title", []))
    return "Untitled Notion note"


def _block_text(block: dict[str, Any]) -> tuple[str, int]:
    block_type = str(block.get("type", ""))
    value = block.get(block_type, {})
    rich_text = value.get("rich_text", [])
    text = _plain_text(rich_text)
    if block_type == "heading_1":
        return f"# {text}", 0
    if block_type == "heading_2":
        return f"## {text}", 0
    if block_type == "heading_3":
        return f"### {text}", 0
    if block_type == "bulleted_list_item":
        return f"- {text}", 0
    if block_type == "numbered_list_item":
        return f"1. {text}", 0
    if block_type == "to_do":
        checked = "x" if value.get("checked") else " "
        return f"- [{checked}] {text}", 0
    if block_type == "quote":
        return f"> {text}", 0
    if block_type == "code":
        language = value.get("language", "plain text") or "plain text"
        return f"```{language}\n{text}\n```", 0
    if block_type == "divider":
        return "---", 0
    if block_type in {"paragraph", "callout"}:
        return text, 0
    return text, 0


def _fetch_blocks(
    page_id: str,
    *,
    token: str,
    api_version: str,
    indent: int = 0,
) -> list[str]:
    lines: list[str] = []
    cursor: str | None = None
    while True:
        query = {"page_size": "100"}
        if cursor:
            query["start_cursor"] = cursor
        url = "https://api.notion.com/v1/blocks/" + urllib.parse.quote(page_id, safe="")
        url += "?" + urllib.parse.urlencode(query)
        payload = _request_json(url, token=token, api_version=api_version)
        for block in payload.get("results", []):
            line, _ = _block_text(block)
            if line:
                prefix = "\t" * indent if indent and not line.startswith("```") else ""
                lines.extend(prefix + part for part in line.splitlines())
            if block.get("has_children"):
                lines.extend(
                    _fetch_blocks(
                        str(block["id"]),
                        token=token,
                        api_version=api_version,
                        indent=indent + 1,
                    )
                )
        if not payload.get("has_more"):
            break
        cursor = payload.get("next_cursor")
        if not cursor:
            break
    return lines


def _render_note(
    *,
    key: str,
    title: str,
    page_id: str,
    page: dict[str, Any],
    body: list[str],
) -> str:
    synced_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    content = "\n".join(body).strip()
    return (
        "---\n"
        f"key: {key}\n"
        f"title: {title}\n"
        f"page_id: {page_id}\n"
        f"synced_at: {synced_at}\n"
        "---\n\n"
        f"# {title}\n\n"
        f"{content}\n"
    )


def _sync_one(
    note: dict[str, str],
    *,
    token: str,
    api_version: str,
    output_dir: Path,
    dry_run: bool,
) -> Path:
    key = note["key"]
    page_id = note["page_id"]
    api_page_id = _api_page_id(page_id)
    title = note.get("title") or key
    filename = note.get("filename") or f"{key}.md"
    page = _request_json(
        "https://api.notion.com/v1/pages/" + urllib.parse.quote(api_page_id, safe=""),
        token=token,
        api_version=api_version,
    )
    body = _fetch_blocks(api_page_id, token=token, api_version=api_version)
    rendered = _render_note(
        key=key,
        title=title,
        page_id=page_id,
        page=page,
        body=body,
    )
    destination = (output_dir / filename).resolve()
    if destination.parent != output_dir.resolve():
        raise NotionSyncError(f"輸出檔名超出提示詞目錄：{filename}")
    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_dir,
            prefix=f".{destination.stem}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(rendered)
            temporary = Path(handle.name)
        temporary.replace(destination)
    return destination


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, epilog="請先設定 NOTION_TOKEN 環境變數；不接受命令列權杖。")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--key", action="append", help="只同步指定代號，可重複使用")
    parser.add_argument("--page-id", help="不使用本機清單，直接同步指定頁面")
    parser.add_argument("--title", help="搭配 --page-id 使用的筆記標題")
    parser.add_argument("--filename", help="搭配 --page-id 使用的輸出檔名")
    parser.add_argument("--api-version", default=DEFAULT_API_VERSION)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def _load_registry(path: Path) -> list[dict[str, str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotionSyncError(f"找不到或無法讀取本機提示詞清單：{path}。請複製 config/prompt_sources.example.json 到本機設定目錄的 prompt_sources.json，填入自己的資料。") from exc
    notes = payload.get("notes")
    if not isinstance(notes, list) or not all(isinstance(item, dict) for item in notes):
        raise NotionSyncError(f"本機提示詞清單需包含 notes 陣列：{path}")
    for item in notes:
        if not all(isinstance(item.get(field), str) and item[field].strip() for field in ("key", "page_id")):
            raise NotionSyncError("本機提示詞清單每筆資料都需要 key 與 page_id")
    return [{str(key): str(value) for key, value in item.items()} for item in notes]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.page_id:
            notes = [{
                "key": args.key[0] if args.key else Path(args.filename or "prompt.md").stem,
                "title": args.title or args.page_id,
                "page_id": args.page_id,
                "filename": args.filename or f"{Path(args.page_id).stem}.md",
            }]
        else:
            notes = _load_registry(args.registry)
            if args.key:
                wanted = set(args.key)
                notes = [note for note in notes if note.get("key") in wanted]
                missing = wanted - {note.get("key") for note in notes}
                if missing:
                    raise NotionSyncError("找不到提示詞代號：" + ", ".join(sorted(missing)))
        if not notes:
            raise NotionSyncError("沒有選取提示詞筆記")
        token = (os.getenv("NOTION_TOKEN") or "").strip()
        if not token:
            raise NotionSyncError("請設定 NOTION_TOKEN 環境變數。")
        for note in notes:
            destination = _sync_one(
                note,
                token=token,
                api_version=args.api_version,
                output_dir=args.output_dir.expanduser().resolve(),
                dry_run=args.dry_run,
            )
            action = "將寫入" if args.dry_run else "已寫入"
            print(f"[✓] {action} {destination}")
        return 0
    except (NotionSyncError, OSError, ValueError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

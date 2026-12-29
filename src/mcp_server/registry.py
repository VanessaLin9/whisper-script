"""MCP tool definitions derived from the Meeting Desk action registry.

This module deliberately has no MCP SDK dependency so the desktop CLI and the
offline test suite continue to work without the optional SDK.
"""
from __future__ import annotations

from typing import Any, Iterable

from src.desktop.service import ACTION_REGISTRY

ALLOWED_ACTIONS = (
    "help", "environment", "list", "list_jobs", "preview", "list_notes_formats",
    "suggest_notes_format", "normalize_notes_format_key", "save_notes_format", "delete_notes_format",
    "handoff", "import_cleaned", "import_job", "import_notes",
)

_WRITE_TEXT = {
    "handoff": "會寫入 LLM inbox 交接工作與會議狀態。",
    "import_cleaned": "會寫入或更新會議清洗稿與狀態。",
    "import_job": "會匯入 outbox 清洗結果、更新清洗稿並封存工作。",
    "import_notes": "會寫入會議記錄 coverage／草稿檔並封存工作。",
    "save_notes_format": "會儲存本機自訂格式。",
    "delete_notes_format": "會刪除本機自訂格式。",
}

# These values describe the actual service behaviour, not merely whether the
# action is read-only.  A destructive action may replace or archive artifacts.
_ANNOTATIONS = {
    "help": (True, False, True),
    "environment": (True, False, True),
    "list": (True, False, True),
    "list_jobs": (True, False, True),
    "preview": (True, False, True),
    "list_notes_formats": (True, False, True),
    "suggest_notes_format": (True, False, True),
    "normalize_notes_format_key": (True, False, True),
    "save_notes_format": (False, False, True),
    "delete_notes_format": (False, True, False),
    "handoff": (False, False, True),
    "import_cleaned": (False, True, False),
    "import_job": (False, True, False),
    "import_notes": (False, False, False),
}


def _json_type(type_name: str) -> dict[str, Any]:
    if type_name == "string_or_array":
        return {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}
    if type_name not in {"string", "boolean", "object", "array"}:
        raise ValueError(f"不支援的 action schema 型別：{type_name}")
    schema: dict[str, Any] = {"type": type_name}
    if type_name == "array":
        schema["items"] = {}
    return schema


def schema_for_action(action: dict[str, Any]) -> dict[str, Any]:
    """Convert one service registry entry to a JSON Schema object."""
    properties: dict[str, Any] = {}
    for name, spec in action["required"].items():
        properties[name] = _json_type(spec)
    for name, spec in action["optional"].items():
        schema = _json_type(spec["type"])
        schema["default"] = spec.get("default")
        properties[name] = schema
    return {
        "type": "object",
        "properties": properties,
        "required": list(action["required"]),
        "additionalProperties": False,
    }


def _is_json_type(value: Any, type_name: str) -> bool:
    """Check JSON Schema's basic types without treating bool as an integer."""
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return False


def validate_json_schema(schema: dict[str, Any], value: Any, path: str = "$") -> list[str]:
    """Return validation errors for the small JSON Schema subset we publish.

    This intentionally stays SDK-independent.  The registry currently needs
    object properties, required fields, additionalProperties, basic types,
    arrays and anyOf; supporting exactly that subset keeps the server and
    offline tests on the same validation path.
    """
    if "anyOf" in schema:
        if any(not validate_json_schema(option, value, path) for option in schema["anyOf"]):
            return []
        return [f"{path} 不符合 anyOf 型別。"]

    type_name = schema.get("type")
    if type_name and not _is_json_type(value, type_name):
        return [f"{path} 必須是 {type_name}。"]

    errors: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path} 請選 {'、'.join(map(str, schema['enum']))}。")
    if type_name == "integer" and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        errors.append(f"{path} 超出允許範圍。")
    if type_name == "object":
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}.{name} 為必要欄位。")
        if schema.get("additionalProperties") is False:
            for name in value:
                if name not in properties:
                    errors.append(f"{path}.{name} 是未知欄位。")
        for name, child_schema in properties.items():
            if name in value:
                errors.extend(validate_json_schema(child_schema, value[name], f"{path}.{name}"))
    elif type_name == "array" and "items" in schema:
        for index, item in enumerate(value):
            errors.extend(validate_json_schema(schema["items"], item, f"{path}[{index}]"))
    return errors


def validate_arguments(schema: dict[str, Any], arguments: Any) -> None:
    """Raise ValueError unless arguments satisfy a published input schema."""
    if not isinstance(arguments, dict):
        raise ValueError("工具 arguments 必須是 object。")
    errors = validate_json_schema(schema, arguments)
    if errors:
        raise ValueError("；".join(errors))


def action_tool_specs(registry: Iterable[dict[str, Any]] = ACTION_REGISTRY) -> list[dict[str, Any]]:
    """Return SDK-neutral MCP tool specifications for the explicit allowlist."""
    by_name = {action["name"]: action for action in registry}
    specs = []
    for name in ALLOWED_ACTIONS:
        action = by_name.get(name)
        if action is None:
            continue
        read_only, destructive, idempotent = _ANNOTATIONS[action["name"]]
        if read_only != action["read_only"]:
            raise ValueError(f"MCP annotation 與 registry read_only 不一致：{action['name']}")
        text = action["summary"]
        if read_only:
            text += "（唯讀；不會寫入會議資料。）"
        else:
            text += f"（{_WRITE_TEXT[action['name']]}）"
        if name == "help":
            text += "另有 workflow_guide，說明每一步如何主動引導使用者。"
        elif name in {"handoff", "import_cleaned", "import_job", "import_notes"}:
            text += "完成後請依 next_step 用白話主動說明下一步並提供選項。"
        specs.append({
            "name": action["name"],
            "description": text,
            "inputSchema": schema_for_action(action),
            "annotations": {
                "readOnlyHint": read_only,
                "destructiveHint": destructive,
                "idempotentHint": idempotent,
            },
            "action": action,
        })
    return specs


def transcription_tool_specs() -> list[dict[str, Any]]:
    """MCP 專用工具，不加入 DesktopService 的 action registry。"""
    definitions = (
        ("transcribe_start", "匯入這台電腦的音檔並開始背景轉錄。language 選填；不帶就用 Meeting Desk 目前設定（預設 auto 自動偵測）。中文為主的中英夾雜會議若誤判，可改選 zh。拖入或附上的音檔若可見本機絕對路徑，直接使用；外層引號與 shell 跳脫先還原。看不到路徑時，先用 agent 的檔案工具找最近音檔並請使用者選。用戶端斷線不會取消進行中的轉錄；新的 MCP 工作階段用同一個 job_id 呼叫 transcribe_status。只有 transcribe_cancel 會取消。",
         {"path": {"type": "string"}, "title": {"type": "string"}, "meeting_time": {"type": "string"}, "language": {"type": "string", "enum": ["auto", "zh", "en", "ja", "ko"]}}, ["path"], False),
        ("transcribe_status", "查看進度百分比、估計剩餘時間、backend 與 language；language 在 Whisper 提供偵測結果時為實際語言，否則為設定語言。完成時 files.raw／files.srt 是 TXT／SRT 絕對路徑。畫面進度文字也會顯示後端。backend 可為「GPU（NVIDIA CUDA）」、「CPU」、「Mac（Metal）」、「Linux（CPU）」或「GPU 失敗，已改用 CPU 完成」。最後一種表示這次結果仍可用，不必重跑。完成時主動詢問是否清洗。",
         {"job_id": {"type": "string"}, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 25}}, ["job_id"], True),
        ("transcribe_cancel", "停止正在執行的轉錄。",
         {"job_id": {"type": "string"}}, ["job_id"], False),
    )
    return [{"name": name, "description": description,
             "inputSchema": {"type": "object", "properties": properties,
                             "required": required, "additionalProperties": False},
             "annotations": {"readOnlyHint": read_only, "destructiveHint": False,
                             "idempotentHint": name != "transcribe_start"}}
            for name, description, properties, required, read_only in definitions]


def open_settings_tool_spec() -> dict[str, Any]:
    return {"name": "open_settings",
            "description": "先呼叫 environment。沒有 NVIDIA、GPU 套件已安裝、使用 Mac 或 Linux 時，不要呼叫 open_settings（section=gpu），直接依建議模型開始轉錄。只有 NVIDIA 套件未安裝、下載中或損毀時，才呼叫此工具標亮 GPU 操作；若誤呼叫，工具會回傳 skipped、reason 與 message，不會開視窗。model、threads 仍會開啟並標亮欄位。此工具不下載套件，也不修改設定；需要操作時轉述 message，請使用者按亮起來的地方。",
            "inputSchema": {"type": "object", "properties": {"section": {"type": "string", "enum": ["gpu", "model", "threads"], "default": "gpu"}}, "required": [], "additionalProperties": False},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}}

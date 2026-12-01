"""Optional MCP 2.x stdio adapter for Meeting Desk."""
from __future__ import annotations

import json
import sys

from src.desktop.service import DesktopService, dispatch
from .registry import ALLOWED_ACTIONS, action_tool_specs, validate_arguments

WORKFLOW_GUIDE = ("每完成一步，請用白話說明剛完成什麼、下一步是什麼、為什麼需要，並主動給使用者選項。"
                  "轉錄在網頁工作台完成後，立刻問『要接著清洗嗎？』並請使用者選提示詞；沒有提示詞就先引導建立。"
                  "清洗完成後請使用者對照原稿確認；確認後再問要不要做筆記。"
                  "MCP 目前沒有開放 process，不能由 MCP 觸發轉錄或轉錄完成時的確認視窗。"
                  "不接 MCP 也可依工作檔契約讀 inbox、寫 outbox。")


def _guide_result(name: str, result: dict) -> dict:
    """只在 MCP 回傳新增引導欄位，不改 DesktopService 的資料。"""
    if name == "help":
        return {**result, "workflow_guide": WORKFLOW_GUIDE}
    if name == "handoff":
        return {**result, "next_step": "交接工作已建立。請讓 AI 助理讀取工作檔、完成清洗或筆記，寫入 outbox；完成後請使用者回工作台匯入結果。"}
    if name in {"import_job", "import_cleaned"}:
        return {**result, "next_step": "清洗稿已匯入。請使用者對照原稿確認內容；確認後主動問要不要做筆記。"}
    if name == "import_notes":
        return {**result, "next_step": "筆記草稿已匯入，請使用者檢查；尚未發布到 Notion。"}
    return result


def _filter_help_result(result: dict, requested_name: str | None) -> dict:
    """Restrict the CLI help payload to actions exposed through MCP."""
    if requested_name is not None:
        if requested_name not in ALLOWED_ACTIONS:
            raise ValueError(f"不允許透過 MCP 查詢的 action：{requested_name}。")
        return result

    allowed = set(ALLOWED_ACTIONS)
    return {
        **result,
        "actions": [action for action in result["actions"] if action["name"] in allowed],
    }


def create_server():
    """Create a low-level MCP server; importing this function needs mcp."""
    try:
        import mcp_types as types
        from mcp.server.lowlevel import Server
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Meeting Desk MCP server 需要選用的 mcp SDK；請在虛擬環境執行 "
            "python3 -m pip install -r requirements-mcp.txt。"
        ) from exc

    specs = action_tool_specs()
    tools = [types.Tool(
        name=spec["name"], description=spec["description"],
        inputSchema=spec["inputSchema"],
        annotations=types.ToolAnnotations(**spec["annotations"]),
    ) for spec in specs]
    by_name = {spec["name"]: spec for spec in specs}

    async def list_tools(_ctx, _params):
        return types.ListToolsResult(tools=tools)

    async def call_tool(_ctx, params):
        try:
            spec = by_name.get(params.name)
            if spec is None:
                raise ValueError(f"不允許的 MCP tool：{params.name}。")
            arguments = params.arguments
            if isinstance(arguments, dict) and "action" in arguments:
                raise ValueError("arguments 不得包含 action；工具名稱會決定 action。")
            validate_arguments(spec["inputSchema"], arguments)
            if params.name == "help" and arguments.get("name") is not None:
                _filter_help_result({}, arguments["name"])
            # Construct per call so Desk setting changes are observed immediately.
            result = dispatch(DesktopService(), {"action": params.name, **arguments})
            if params.name == "help":
                result = _filter_help_result(result, arguments.get("name"))
            result = _guide_result(params.name, result)
        except Exception as exc:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(exc))], isError=True,
            )
        encoded = json.dumps(result, ensure_ascii=False)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=encoded)],
            structuredContent=result,
        )

    # The low-level server's list handler is authoritative; the closure keeps
    # the explicit allowlist and registry snapshot together.
    return Server(
        "meeting-desk", version="1", on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda name: by_name.get(name, {}).get("inputSchema"),
    )


def main() -> int:
    try:
        from mcp.server.stdio import stdio_server
    except ModuleNotFoundError:
        print(
            "Meeting Desk MCP server 需要 mcp SDK；請先執行 "
            "python3 -m pip install -r requirements-mcp.txt（建議使用 venv）。",
            file=sys.stderr, flush=True,
        )
        return 1

    import asyncio

    async def run():
        server = create_server()
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    asyncio.run(run())
    return 0

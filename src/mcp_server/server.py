"""Optional MCP 2.x stdio adapter for Meeting Desk."""
from __future__ import annotations

import asyncio
import json
import sys
import logging
from src.agent_connection import mark_mcp_seen
from src.desktop.service import REPO

from .transcription import AudioPathError, TranscriptionManager, safe_error_summary
from src.web_ui.ui_control import open_settings

from src.desktop.service import DesktopService, DuplicateImportError, dispatch, public_error
from src.prompt_profiles import BUILTIN_PROFILE_KEY
from .registry import ALLOWED_ACTIONS, action_tool_specs, transcription_tool_specs, open_settings_tool_spec, validate_arguments

WORKFLOW_GUIDE = ("每完成一步，請用白話說明剛完成什麼、下一步是什麼、為什麼需要，並主動給使用者選項。"
                  "使用者拖入或附上音檔且可見本機絕對路徑時，還原外層引號或 shell 跳脫後，直接交給 transcribe_start，勿請使用者重打。"
                  "若附件只有內容、看不到路徑，請說明 MCP 只能讀這台電腦的檔案；用自己的檔案工具在設定的會議資料夾、~/Downloads、語音備忘錄匯出位置找最近音檔，列出候選請使用者選，支援確認框就使用。"
                  "若仍找不到，請使用者在 Finder 對音檔按右鍵、按住 Option，選「拷貝為路徑名稱」並貼上。"
                  "透過 MCP 處理錄音時，預設從轉錄一路協助到清洗完成：用 transcribe_start 開始，"
                  "用 transcribe_status 查進度；轉錄一完成就主動問『要接著清洗嗎？』並讓使用者選提示詞。"
                  "支援確認按鈕的用戶端會收到詢問；其他情況請依 next_step 用文字詢問。"
                  "沒有自訂提示詞時可直接使用內建校字選項；有自訂提示詞時也可選內建校字。清洗完成後請使用者對照原稿確認。"
                  "會議記錄為選用；可先用 list_notes_formats 看格式，預設 auto 會依內容整理。背景提示詞可留空。"
                  "不接 MCP 也可依工作檔契約讀 inbox、寫 outbox。")

PATH_ERROR_NEXT_STEP = ("MCP 只能讀這台電腦的檔案。若附件有本機絕對路徑，還原外層引號或 shell 跳脫後重試；"
                        "否則用自己的檔案工具在設定的會議資料夾、~/Downloads、語音備忘錄匯出位置找最近音檔，列候選請使用者選（支援確認框就使用）。"
                        "仍找不到時，請使用者在 Finder 對檔案按右鍵、按住 Option，選「拷貝為路徑名稱」並貼上。")

TRANSCRIPTION_HELP = [{"name": spec["name"], "summary": spec["description"],
                       "required": spec["inputSchema"]["required"],
                       "optional": [key for key in spec["inputSchema"]["properties"]
                                    if key not in spec["inputSchema"]["required"]]}
                      for spec in transcription_tool_specs()]
UI_HELP = [{"name": open_settings_tool_spec()["name"], "summary": open_settings_tool_spec()["description"],
            "required": [], "optional": ["section"]}]


def _completion_step(profiles):
    custom = [item for item in profiles if item["key"] != BUILTIN_PROFILE_KEY]
    if not custom:
        return "轉錄和預清洗已完成。請現在主動問使用者『要接著清洗嗎？』；可直接選內建校字清洗，也可不清洗、直接使用 TXT／SRT。"
    choices = "、".join(item["label"] for item in custom)
    return f"轉錄和預清洗已完成。請現在主動問使用者『要接著清洗嗎？』；自訂提示詞可選 {choices}，也可選內建校字清洗。不清洗、直接使用 TXT／SRT 也可以。"


def _failure_step(result):
    reason = result.get("error_summary")
    detail = f"：{reason}" if reason else ""
    return f"轉錄沒有完成。請向使用者說明錯誤{detail}。可檢查音檔或修正環境後重試。"


async def _completed_status(manager, job_id, ctx, result):
    service = DesktopService()
    try:
        profiles = [item for item in service.environment()["profiles"] if item["available"]]
    except Exception:
        profiles = []
    result["next_step"] = _completion_step(profiles)
    warnings = result.get("meeting", {}).get("warnings") or []
    if warnings:
        result["warnings"] = warnings
        result["next_step"] = " ".join(warning["message"] for warning in warnings) + " " + result["next_step"]
    if result.get("handoff_error"):
        result["next_step"] = (f"使用者已選擇清洗，但建立交接失敗：{result['handoff_error']}。"
                               "請用 handoff 工具重試，或請使用者到工作台處理。")
        return result
    if result.get("handoff"):
        result["next_step"] = "清洗交接已建立。請讓 AI 完成清洗，再請使用者匯入並對照原稿確認；也可先查看交接工作。"
        return result
    if not manager.claim_completion(job_id) or not profiles:
        return result
    capabilities = getattr(ctx.session, "client_capabilities", None)
    if capabilities is None:
        params = getattr(ctx.session, "client_params", None)
        capabilities = getattr(params, "capabilities", None)
    if not getattr(capabilities, "elicitation", None):
        return result
    choices = "、".join(f"{item['label']}（{item['key']}）" for item in profiles)
    try:
        schema = {"type": "object", "properties": {
            "profile": {"type": "string", "title": "清洗提示詞", "enum": [item["key"] for item in profiles]}},
            "required": ["profile"]}
        response = await ctx.session.elicit(f"轉錄已完成，要接著清洗嗎？若要清洗，請選擇提示詞：{choices}。", schema)
        profile = (response.content or {}).get("profile") if response.action == "accept" else None
        if profile not in {item["key"] for item in profiles}:
            return result
        try:
            handoff = await asyncio.to_thread(
                dispatch, service, {"action": "handoff", "folder": result["meeting"]["id"],
                                    "profile": profile})
        except Exception as exc:
            reason = safe_error_summary(exc)
            manager.set_handoff_error(job_id, reason)
            result["handoff_error"] = reason
            result["next_step"] = (f"使用者已選擇清洗，但建立交接失敗：{reason}。"
                                   "請用 handoff 工具重試，或請使用者到工作台處理。")
            return result
        handoff = _guide_result("handoff", handoff)
        manager.set_handoff(job_id, handoff)
        result["handoff"] = handoff
        result["next_step"] = "已依選定提示詞建立清洗交接。請讓 AI 讀取工作檔並完成清洗，再請使用者回工作台匯入、對照原稿確認；也可先暫停清洗。"
    except Exception:
        # 確認視窗或交接失敗，仍讓 agent 用文字帶使用者完成流程。
        pass
    return result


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
        if requested_name == "open_settings":
            spec = open_settings_tool_spec()
            return {"action": {"name": spec["name"], "summary": spec["description"],
                               "required": {}, "optional": {"section": "gpu／model／threads，預設 gpu"},
                               "returns": ["ok", "opened", "focused", "section", "gpu", "recommended_model", "message", "next_step"],
                               "read_only": True}}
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

    manager = TranscriptionManager()
    specs = action_tool_specs() + transcription_tool_specs() + [open_settings_tool_spec()]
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
            try:
                validate_arguments(spec["inputSchema"], arguments)
            except ValueError as exc:
                if params.name.startswith("transcribe_"):
                    raise ValueError(str(exc).replace("integer", "整數").replace("string", "文字").replace("object", "資料物件")) from exc
                raise
            try:
                mark_mcp_seen(REPO)
            except OSError:
                logging.getLogger(__name__).warning("無法記錄 MCP 最近連線時間")
            if params.name == "help" and arguments.get("name") is not None:
                _filter_help_result({}, arguments["name"])
            if params.name == "open_settings":
                result = await asyncio.to_thread(open_settings, **arguments)
            elif params.name == "transcribe_start":
                result = await asyncio.to_thread(manager.start, **arguments)
            elif params.name == "transcribe_status":
                result = await asyncio.to_thread(manager.status, **arguments)
                if result["status"] == "completed":
                    result = await _completed_status(manager, arguments["job_id"], _ctx, result)
                elif result["status"] == "running":
                    result["next_step"] = "正在轉錄。請向使用者說明可能要幾分鐘；可繼續用 transcribe_status 查看進度，或用 transcribe_cancel 停止。"
                elif result["status"] == "cancelled":
                    result["next_step"] = "轉錄已取消。可換音檔重試，或先檢查已匯入的會議資料。"
                else:
                    result["next_step"] = _failure_step(result)
                meta = getattr(params, "_meta", None)
                token = getattr(meta, "progressToken", None) or getattr(meta, "progress_token", None)
                if token is None and hasattr(params, "model_dump"):
                    token = (params.model_dump(by_alias=True).get("_meta") or {}).get("progressToken")
                if token is not None:
                    try:
                        await _ctx.session.report_progress(len(result["progress_events"]), message=result["stage"])
                    except Exception:
                        pass  # 通知失敗不影響查狀態。
            elif params.name == "transcribe_cancel":
                result = await asyncio.to_thread(manager.cancel, **arguments)
            else:
                # Construct per call so Desk setting changes are observed immediately.
                if params.name == "help" and arguments.get("name") == "open_settings":
                    result = _filter_help_result({}, "open_settings")
                else:
                    result = dispatch(DesktopService(), {"action": params.name, **arguments})
                if params.name == "help":
                    result = _filter_help_result(result, arguments.get("name"))
                    result = {**result, "mcp_transcription_tools": TRANSCRIPTION_HELP, "mcp_ui_tools": UI_HELP}
                result = _guide_result(params.name, result)
        except Exception as exc:
            if isinstance(exc, DuplicateImportError):
                detail = {**public_error(exc), "next_step": "這場會議已在工作台；請選取既有會議繼續處理。"}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(detail, ensure_ascii=False))],
                    structuredContent=detail, isError=True,
                )
            if isinstance(exc, AudioPathError):
                detail = {"error": str(exc), "next_step": PATH_ERROR_NEXT_STEP}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(detail, ensure_ascii=False))],
                    structuredContent=detail, isError=True,
                )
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
    server = Server(
        "meeting-desk", version="1", on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda name: by_name.get(name, {}).get("inputSchema"),
    )
    server.transcription_manager = manager
    return server



async def _serve_stdio(server, read_stream, write_stream):
    try:
        await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        # 斷線只結束這個 stdio 工作階段。進行中的轉錄在獨立背景程序，不在這裡取消。
        await asyncio.to_thread(server.transcription_manager.close)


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
            await _serve_stdio(server, read_stream, write_stream)

    asyncio.run(run())
    return 0

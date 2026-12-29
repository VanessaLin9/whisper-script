# Meeting Desk Agent 指南

## 這個 repo 是什麼

`whisper-script` 是 macOS 上的會議錄音、Whisper 轉錄與 Meeting Desk 本機工作流程。Meeting Desk 會把音訊整理成會議資料夾，產生 raw／預清洗稿，再透過本機 `.llm_jobs` 交接給 agent；agent 只寫 outbox 結果，Desk 負責驗證、人工確認與匯入。

## CLI 呼叫

從 repo 根目錄以一行 JSON 呼叫：

```bash
echo '{"action":"help"}' | python3 -m src.desktop
echo '{"action":"list_jobs"}' | python3 -m src.desktop
```

stdout 可能先有 `type=progress` 的進度事件，最後一定是 `type=result`。成功結果是 `{"type":"result","ok":true,...}`；失敗結果是 `{"type":"result","ok":false,"error":"..."}`。完整且最新的 action、必要／選填參數、回傳欄位與是否可取消，請以 `help` 為準；`{"action":"help","name":"list_jobs"}` 可只查一個 action。

## 會議資料根目錄

Desk 依下列順序決定根目錄，前者存在設定時優先：

1. `.local/desktop_settings.json` 的 `output_root`
2. repo `.env` 的 `MEETING_RECORDS_DIR`
3. `~/MeetingRecords`

測試或 agent 開發時，請將 `output_root` 指向暫存目錄。不要讀寫正式的會議資料夾（MeetingRecords），也不要修改 `.env` 或 `.local/`。

## 典型流程

1. 轉寫音訊，產生 raw TXT／SRT。
2. `process` 完成 deterministic 預清洗；`handoff` 建立 clean job。
3. agent 依 [docs/llm-job-contract.md](docs/llm-job-contract.md) 讀 inbox，將清洗稿與 result JSON 寫到 outbox；Desk 用 `import_job` 或 `import_cleaned` 匯入。
4. 人工檢查清洗稿後呼叫 `review`。這是人工關卡，會自動建立 notes job。
5. agent 完成 notes job 後呼叫 `import_notes`；寫入 Notion 仍必須取得人同意，本 repo 不會自動發布。

## 本機網頁介面（Windows／Mac 瀏覽器）

從 repo 根目錄執行 `python3 -m src.web_ui`。終端機會印出含當次 session token 的完整網址並開啟預設瀏覽器；只在 `127.0.0.1` 提供服務。若預設的 8765 埠被佔用，會改用空閒埠。關閉終端機中的程式即可停止服務。請勿轉傳該網址。

網頁使用與原生 Desk 相同的 `DesktopService` action。打包視窗以系統原生對話框選音檔；純瀏覽器選檔或拖放時，音檔只經 loopback 暫存並於匯入後刪除。貼路徑仍可在進階選項使用；清洗稿仍以本機絕對路徑匯入。會議資料夾仍受 action 層限制。`process` 可顯示進度並取消；人工確認清洗稿後才可匯入會議記錄。此介面不會發布到 Notion。Mac 原生 Desk 仍可照常使用。

## MCP server

Meeting Desk 另提供選用的本機 MCP stdio server。建議使用虛擬環境安裝依賴：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-mcp.txt
.venv/bin/python -m src.mcp_server
```

Cursor `mcp.json` 範例（將 `/絕對路徑/whisper-script` 換成 repo 路徑）：

```json
{
  "mcpServers": {
    "meeting-desk": {
      "command": "/絕對路徑/whisper-script/.venv/bin/python",
      "args": ["-m", "src.mcp_server"],
      "cwd": "/絕對路徑/whisper-script"
    }
  }
}
```

Codex `~/.codex/config.toml` 可使用：

```toml
[mcp_servers.meeting-desk]
command = "/絕對路徑/whisper-script/.venv/bin/python"
args = ["-m", "src.mcp_server"]
cwd = "/絕對路徑/whisper-script"
```

Windows 對應寫法：`command = "C:\\絕對路徑\\whisper-script\\.venv\\Scripts\\python.exe"`，`args = ["-m", "src.mcp_server"]`，並將 `cwd` 設為 repo 絕對路徑。

開放工具為 `help`、`environment`、`open_settings`（需要操作時只開啟並提示設定畫面；GPU 不需操作時直接跳過）、`list`、`list_jobs`、`preview`（唯讀），以及 `transcribe_start`、`transcribe_status`、`transcribe_cancel`（開始、查詢、取消轉錄），和 `handoff`、`import_cleaned`、`import_job`、`import_notes`（交接用寫入）。`review` 保留給 Vanessa 的人工關卡；`settings`、`rename`、`save_edit`、`import`、`process`、`inspect` 不直接開放；轉錄只透過上述 MCP 工具安全地匯入、背景處理。寫入 Notion 不是 MCP 工具，仍須人同意。

助理在選模型或 GPU 前先呼叫 `environment`，依 `gpu.detected`、`gpu.package_status`、`recommended_model`、`advice` 與目前設定直接給建議：Windows 沒有 NVIDIA 用 small、套件已安裝就直接轉錄、Mac 用 medium 並自動使用 Metal、Linux 用 CPU；這幾種情況不要呼叫 `open_settings(section=gpu)`，也不要請使用者去設定頁。只有 NVIDIA 套件未安裝、下載中或損毀時才呼叫 `open_settings(section=gpu)`，再請使用者按亮起來的地方。就算誤呼叫，工具也會回傳 `skipped=true` 與說明原因的 `message`，不會開視窗。Mac 誤呼叫時 `reason` 為 `macos_metal`，Linux 為 `linux_cpu`。`section=model` 或 `threads` 仍可開啟並標亮。`transcribe_start` 只需音檔路徑，`transcribe_status` 可核對後端、進度及完成後的 `files.raw`／`files.srt`。MCP 不開放設定或下載工具；完整欄位與例外處理見 [給 AI 助理：怎麼幫使用者選](docs/agent-guide.md#給-ai-助理怎麼幫使用者選)。

換電腦時重新 clone repo、建立 venv、安裝 `requirements-mcp.txt`，確認 Meeting Desk 的環境與本機提示詞設定，再把上述範例中的絕對路徑改成新電腦路徑；不要搬移或提交 `.env`、`.local/` 或 `~/.codex` 設定。

### Agent 不得動的檔案

Agent 不得修改 inbox request、`desktop_state.json`、raw、prepared、SRT 或音訊。也不要直接覆寫 cleaned；清洗結果必須依 job 契約寫入 outbox，再由 Desk 驗證匯入。不要把逐字稿內容放進 job JSON 或聊天交接。

## 測試

測試不使用正式會議資料；請沿用測試的暫存隔離方式。完整回歸測試：

```bash
bash tests/run_tests.sh
```

網頁首次設定畫面只會在打包版自動出現。測試或驗收可設定 `MEETING_DESK_FORCE_WIZARD=1` 強制顯示；同時用 `WHISPER_SCRIPT_CONFIG_DIR`、`WHISPER_SCRIPT_DATA_DIR`、`MEETING_RECORDS_DIR` 指向暫存資料夾，不要碰正式會議資料。

Agent 每完成一步，都要用白話告訴使用者剛完成什麼、下一步是什麼、為什麼需要，並主動提供選項。流程為轉錄、選提示詞並清洗、請使用者確認清洗稿、再詢問是否做筆記。沒有自訂提示詞時可用內建校字選項直接清洗，也可引導建立自訂提示詞。轉錄一完成就主動問「要接著清洗嗎？」，不可等使用者自己下指令。透過 MCP 處理錄音時，預設從轉錄一路協助到清洗完成：開始轉錄後定期查進度，轉錄完成立刻詢問要不要清洗，並請使用者選提示詞。支援確認按鈕的助理會跳出詢問；否則用文字詢問。若轉錄由網頁完成，先指出畫面上的 TXT／SRT 路徑與「打開資料夾」，再從會議清單與工作清單接續引導。

使用者拖入或附上音檔且可見本機絕對路徑時，還原外層引號或 shell 跳脫（如 `\ `）後直接呼叫 `transcribe_start`，不要請使用者重打。若只收到檔案內容、看不到路徑，先說明 MCP 只能讀這台電腦上的檔案；用 agent 自己的檔案工具在設定的會議資料夾、`~/Downloads`、語音備忘錄匯出位置找最近音檔，列出候選請使用者選，支援確認框時使用確認框。若仍找不到，請使用者在 Finder 對檔案按右鍵、按住 Option，選「拷貝為路徑名稱」並貼上；不用新增 MCP 工具。

Job 的欄位、路徑、hash、outbox result 與匯入限制，請看 [docs/llm-job-contract.md](docs/llm-job-contract.md)。

## 平台相關層

`src/platform_support.py` 集中處理作業系統判斷、預設路徑、`.desktop.lock` 檔案鎖、執行檔查找、剪貼簿與在資料夾中顯示。macOS／Linux 的預設會議根目錄是 `Path.home() / "MeetingRecords"`；Windows 的設定與資料預設分別位於 `%APPDATA%/WhisperScript` 與 `%LOCALAPPDATA%/WhisperScript`。

環境變數優先順序如下：明確的 action／desktop settings 設定，其次是既有的 `MEETING_RECORDS_DIR`、`WHISPER_ROOT`、`PROMPT_NOTES_DIR` 或執行檔專用變數，最後才使用平台預設值。設定目錄可用 `WHISPER_SCRIPT_CONFIG_DIR` 覆寫，資料目錄可用 `WHISPER_SCRIPT_DATA_DIR` 覆寫。執行檔可用 `WHISPER_CLI`、`FFMPEG`、`FFPROBE` 覆寫。

## 轉寫命令列入口

從 repo 根目錄可直接執行 `python3 -m src.workflow_cli transcribe-english`（互動輸入既有音檔）或 `python3 -m src.workflow_cli multi-lang <segments_folder>`（批次轉寫 `segment_*.wav`）。這兩個 Python 入口不需要 Bash；`scripts/transcribe-english.sh` 與 `scripts/multi-lang.sh` 保留為 macOS 上的薄包裝。環境設定仍從 repo `.env` 讀取，輸出及失敗紀錄沿用既有位置。

## 不可公開的資訊

金鑰、token、密碼、OAuth 憑證與 session token 一律不得進 git、打包產物或 log。只能放在不追蹤的 `.env`、本機資料目錄或環境變數；範例檔只放明顯假值。新增需要金鑰的功能前，先和 Vanessa 確認存放位置。若發現金鑰已經進 git，立即停下回報，不可自行改寫歷史。

Notion 頁面與資料庫的 ID、連結、data source ID、工作區名稱、私人的頁面或資料庫名稱、提示詞內文與識別資訊（標籤、page ID），以及公司內部詞彙，都不能進 git。這項規則適用於程式碼、註解、文件、測試資料、設定檔、範例檔、commit 訊息、PR 標題與描述、issue、release notes。

需要這些資料時，放在不追蹤的本機設定，例如 `<config_dir>/prompt_sources.json`（Mac 開發模式為 `.local/prompt_sources.json`）或環境變數；repo 只放 `config/prompt_sources.example.json` 之類含明顯假值的範例。測試只能用全零 UUID、`example-page-id`、`https://example.invalid/page` 等假資料。Agent 撰寫 commit 訊息、PR 描述或 release notes 時，只用需求單名描述需求，不貼頁面連結或 ID。

提示詞筆記位於本機資料目錄的 `prompt_notes/`（Mac 開發模式為 `.local/prompt_notes/`）。front matter 使用 `key`、`title`、`page_id`、`synced_at`；沒有自訂筆記時，Desk 自動選內建校字提示詞，清洗交接仍可使用；pipeline 仍保留 `new`。

## 提示詞建立與搬移

網頁工作台的「提示詞」可查看目錄、建立通用範例、開啟資料夾，以及匯出／匯入。沒有自訂提示詞時可直接用內建校字清洗，也可選擇用範例開始、從舊電腦匯入或自己新增 Markdown。範例建立後請使用者改寫內容，再重新整理提示詞。

DesktopService 新增 `prompts_info`、`create_prompt_template`、`open_prompts_dir`、`export_prompts`（`destination` 絕對路徑）、`import_prompts`（`source` 絕對路徑）。匯出與匯入都預設 `dry_run: true`，必須先預覽取得 `preview_token`，確認後帶 token 呼叫 `dry_run: false` 才寫檔；來源或選項改變時要重新預覽。匯出預覽會掃描移除同步欄位後實際寫進 zip 的內容，列出 Notion 連結／頁面 ID、疑似金鑰或 token、本機絕對路徑的提示詞與次數，不回傳敏感片段。`on_warning: "all"` 匯出全部，`"exclude"` 排除有警告的提示詞。匯入衝突預設 `skip`；`on_conflict: "rename"` 會另存成 `<key>-2`、`-3` 等，不覆蓋。這五個 action 刻意不開放 MCP，避免 agent 任意讀寫本機檔案。

匯出為扁平 `<key>.md` 與 `manifest.json`（版本 1、UTC 匯出時間、檔名與 sha256）。移除 front matter 的 `source`、`page_id`、`synced_at`，保留其他欄位與內文；舊格式筆記會補上可搬移的 front matter，key 保持原樣。key 限 1–64 個 NFC 正規化後字元，可用 Unicode 字母與數字、空白、底線、連字號；拒絕路徑分隔符號、控制字元、Windows 禁用字元、開頭或結尾空白與句點，以及 `..`。`new` 與 Windows 裝置保留名稱不分大小寫皆拒絕；撞名以 NFC 加 casefold 比對，另存新名稱亦遵守 64 字元上限。不搬移同步清單或憑證。匯入後 `source` 為 `imported`。檔案只存本機、不上傳；分享前請使用者自行檢查內容。

macOS 打包版提示詞位於 `~/Library/Application Support/Meeting Desk/prompt_notes/`，Windows 預設位於 `%LOCALAPPDATA%/WhisperScript/prompt_notes/`；macOS 開發版預設為 `.local/prompt_notes/`。詳細格式、限制與路徑覆寫請見 [操作指南](docs/agent-guide.md#建立與搬移自己的提示詞)。

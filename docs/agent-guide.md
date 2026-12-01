# 接上 AI 助理

Meeting Desk 在這台電腦轉錄音檔。清洗逐字稿和製作筆記需要你自己的 AI 助理接手；程式本身不帶金鑰，也不會自行呼叫 AI。

先在此專案資料夾建立 Python 虛擬環境，安裝 `requirements-mcp.txt`。在 Cursor 的 MCP 設定檔加入以下內容，把佔位路徑換成你電腦上這個專案的實際路徑：

```json
{
  "mcpServers": {
    "meeting-desk": {
      "command": "<專案路徑>/.venv/bin/python",
      "args": ["-m", "src.mcp_server"],
      "cwd": "<專案路徑>"
    }
  }
}
```

Codex 的 `config.toml` 可加入：

```toml
[mcp_servers.meeting-desk]
command = "<專案路徑>/.venv/bin/python"
args = ["-m", "src.mcp_server"]
cwd = "<專案路徑>"
```

Windows 請把執行檔路徑改成 `<專案路徑>\\.venv\\Scripts\\python.exe`。接好後，助理可以列出會議與待辦工作、讀取預覽、建立清洗或筆記交接、匯入結果。轉錄請在 Meeting Desk 網頁工作台按「轉錄並整理」；MCP 目前沒有開放轉錄工具。

完成轉錄後，請助理主動問你要不要清洗，並讓你從現有提示詞中選一個。沒有提示詞時，先建立本機提示詞筆記。助理完成清洗後，回到工作台匯入清洗稿並對照原稿確認。確認後，助理再問要不要做筆記。每一步，助理都應說明已完成什麼、下一步為何需要，以及可選的做法。會議記錄不會自動發布。

不接 MCP 也可以：助理依照[工作檔契約](llm-job-contract.md)讀取 `.llm_jobs` 的 inbox，將結果寫到 outbox，再由 Meeting Desk 驗證匯入。請勿直接覆寫原稿或清洗稿。

## 建立與搬移自己的提示詞

在網頁工作台按「提示詞」，可以查看提示詞數量與實際目錄。沒有提示詞時，工作台會提供「用範例開始」「從舊電腦匯入」「自己在資料夾新增」三個選項。範例是通用的清洗指示；建立後請開啟提示詞資料夾，用文字編輯器改寫內容，再按「重新整理提示詞」。Markdown 開頭須有完整的 `---` front matter，包含 `key` 與建議填寫的 `title`。搬移使用的 key 限 1–64 個小寫英數、底線或連字號，不可用 `new` 或 Windows 裝置保留名稱。

提示詞目錄由 `default_prompt_notes_dir()` 決定：macOS 開發版預設是 repo 的 `.local/prompt_notes/`；macOS 打包版是 `~/Library/Application Support/Meeting Desk/prompt_notes/`；Windows 開發版與打包版預設是 `%LOCALAPPDATA%/WhisperScript/prompt_notes/`（未設定該環境變數時使用使用者的 `AppData/Local`）。Linux 預設是 repo 的 `.local/prompt_notes/`。開發版可用 `PROMPT_NOTES_DIR` 或 `WHISPER_SCRIPT_DATA_DIR` 覆寫；打包版使用應用程式資料目錄。請以介面顯示的實際路徑為準。

換電腦前按「匯出」，輸入尚未存在的 zip 絕對路徑。匯出只包含有效的 `.md` 提示詞，每份以 `<key>.md` 扁平存放，另有 `manifest.json`：`format_version: 1`、UTC `exported_at`、`files` 陣列（各筆 `name` 與 `sha256`）。匯出會移除 front matter 的 `source`、`page_id`，其餘欄位與內文保留；不含同步清單、環境設定或憑證。無效或重複 key 會略過並回報。檔案只會存在你的電腦，不會自動上傳；內容可能仍含內部用語，分享前請自行檢查。

新電腦按「匯入」，輸入 zip 或含 `.md` 的資料夾絕對路徑，先看新增、衝突、無效項目與原因，確認後才套用。預設跳過重複 key 與既有檔名，絕不覆蓋；勾選「衝突時另存新名稱」會依序使用 `<key>-2`、`-3` 等，並同步改寫 front matter 與檔名（過長時縮短原 key，維持 64 字元上限）。匯入後移除同步來源欄位並設定 `source: imported`。只接受扁平一般檔案，不跟隨符號連結；最多 200 份提示詞、單檔 256 KB、總量 8 MB，檔案須為 UTF-8；若提供 manifest，會驗證清單與 sha256。

CLI 與網頁共用以下 action；完整參數與回傳欄位可用 `help` 查詢：

- `prompts_info`：回傳目錄 `path` 與數量 `count`，不建立目錄。
- `create_prompt_template`：建立 `my-prompt.md`，重名時使用 `my-prompt-2.md` 等。
- `open_prompts_dir`：建立並開啟提示詞目錄。
- `export_prompts`：必要參數 `destination`（zip 的絕對路徑），已存在就拒絕。
- `import_prompts`：必要參數 `source`（zip 或目錄絕對路徑）；`dry_run` 預設 `true`，`on_conflict` 預設 `skip`，可選 `rename`。先預覽取得 `preview_token`，再以相同來源、選項及該 token 呼叫 `dry_run: false`。來源或匯入計畫改變時必須重新預覽；無效項目不匯入。

這五個 action 刻意不加入 MCP 工具或其 help，避免 agent 任意讀寫使用者的本機檔案。請由使用者在網頁或 CLI 明確指定搬移路徑。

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

Windows 請把執行檔路徑改成 `<專案路徑>\\.venv\\Scripts\\python.exe`。接好後，助理可以列出會議與待辦工作、讀取預覽、建立清洗或筆記交接、匯入結果。你可以把音檔拖入或附給助理，也可以在 Meeting Desk 網頁工作台按「轉錄並整理」。助理會定期查進度，完成後接著帶你清洗。

助理若看得到音檔的本機絕對路徑（例如終端機拖曳貼上的路徑或 IDE 附件路徑），會還原外層引號與 `\ ` 等 shell 跳脫，直接用 `transcribe_start` 轉錄，無須你重打。若附件只有檔案內容、看不到路徑，MCP 只能讀這台電腦上的檔案；助理會用自己的檔案工具在設定的會議資料夾、`~/Downloads`、語音備忘錄匯出位置找最近音檔，列出候選請你選，支援確認框時會使用確認框。若仍找不到，請在 Finder 對檔案按右鍵、按住 Option，選「拷貝為路徑名稱」並貼上。

完成轉錄後，助理會主動問你要不要清洗，並讓你從現有提示詞中選一個。支援確認按鈕的助理會跳出按鈕供你選擇；其他助理會用文字詢問。沒有提示詞時，先建立本機提示詞筆記。助理完成清洗後，回到工作台匯入清洗稿並對照原稿確認。確認後，助理再問要不要做筆記。每一步，助理都應說明已完成什麼、下一步為何需要，以及可選的做法。會議記錄不會自動發布。

不接 MCP 也可以：助理依照[工作檔契約](llm-job-contract.md)讀取 `.llm_jobs` 的 inbox，將結果寫到 outbox，再由 Meeting Desk 驗證匯入。請勿直接覆寫原稿或清洗稿。

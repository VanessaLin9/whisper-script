# 接上 AI 助理

## Mac 安裝（由 agent 執行）

使用者只需說「幫我安裝 Meeting Desk」並提供官方 repo：<https://github.com/VanessaLin9/whisper-script>。Agent 在使用者家目錄選一個新的專案資料夾（例如 `~/whisper-script`）。

安裝範例資料夾若已經存在，先看它是什麼，不要直接沿用：

- 不是 git 資料夾，或 remote 不是官方 repo `https://github.com/VanessaLin9/whisper-script`：換一個新資料夾名稱，不可沿用。
- 是官方 repo，但裡面已有未提交的修改，或使用者說這是自己在開發的 checkout：換一個新資料夾（例如 `~/MeetingDesk`），不可沿用，以免安裝和編譯蓋到開發中的檔案。
- 是乾淨的 Meeting Desk clone，而且使用者就是要在這裡安裝：可以在該資料夾繼續，並先確認既有設定。
- 不確定時，改用新資料夾。

接著執行：

```bash
git clone https://github.com/VanessaLin9/whisper-script.git ~/whisper-script
cd ~/whisper-script
bash scripts/install-mac.sh
```

腳本會檢查 Xcode 命令列工具、Python 3.10+、FFmpeg、CMake，必要時才需要 Homebrew；然後從 ggml-org 官方來源取得 whisper.cpp，以 Metal 編譯 whisper-cli，從官方 Hugging Face 來源下載 medium 多語言模型並核對大小與 SHA-256，建立 `.venv`、安裝 MCP 依賴、編譯並開啟原生 App。所有步驟都可重跑。Agent 可先用 `--dry-run` 只檢查，`--no-open` 只安裝不開 App；進階參數 `--repo`、`--whisper-root`、`--model-dir` 接絕對路徑，`--model small|medium` 可選模型，`--skip-model` 略過模型但首次轉錄前仍須下載。`--help` 列出用法。自訂安裝位置時，先確認 Meeting Desk 目前設定的 whisper.cpp 路徑；腳本不覆寫既有設定。

讀取最後一行 `RESULT: ok|needs_user|failed` 並核對退出碼：`0` 表示成功，`10` 表示要使用者完成系統操作後重跑，其他非零表示失敗。`--dry-run` 的 `ok` 只代表檢查完成，尚未安裝。遇到 `needs_user`，先用白話告訴使用者要看哪個視窗、按哪裡，等使用者完成後再執行同一腳本。遇到 `failed`，向使用者說明腳本顯示的原因與下一步；不要把逐字稿、錄音或本機設定內容貼進聊天。

全新的 Mac 可能會跳出這些視窗，都屬正常，請用白話先告訴使用者再讓他操作：

- Xcode 命令列工具安裝視窗：按「安裝」並等待完成。
- Homebrew 尚未安裝時，依 <https://brew.sh> 的官方說明安裝；系統若要求輸入電腦密碼，只在那個系統視窗輸入，不要把密碼貼給助理。
- 編譯 whisper.cpp 時，終端機會出現大量訊息和警告。這是正常的，只要最後一行是 `RESULT: ok` 就代表成功。

Agent 不索取密碼、金鑰或 token，不繞過系統視窗，不覆寫 `.env` 或既有 `desktop_settings.json`，也不讀寫真實會議資料。首次開 App 若 macOS 詢問權限，依用途由使用者決定是否允許。

安裝完成後，腳本會呼叫 `agent_connection` 並印出狀態、MCP 設定和給 agent 的指示。若顯示「可以接上」或「已接上」，agent 將 `config_json` 加入自己所用的 MCP 客戶端設定，重新載入，再呼叫 `meeting-desk` 的唯讀 `environment` 驗證；腳本本身不修改 agent 設定。若 MCP 檢查失敗，依畫面上的 `hint` 與安裝指令處理後再驗證。Windows 使用者請改用 [README 的 Windows 安裝檔](../README.md#下載)。

### App 放在哪裡、之後怎麼打開

App 裝在專案資料夾裡的 `.local/Meeting Desk.app`，例如 `~/whisper-script/.local/Meeting Desk.app`。它不在「應用程式」資料夾，Launchpad 裡也找不到。`.local` 以點開頭，Finder 預設會隱藏。

之後要再開：

1. 請助理執行 `open "<專案路徑>/.local/Meeting Desk.app"`。
2. 或在 Finder 按 Command+Shift+. 顯示隱藏項目，打開專案資料夾裡的 `.local`，雙擊 `Meeting Desk.app`。
3. 想以後好找，把 `Meeting Desk.app` 拖到 Dock，之後從 Dock 打開。助理也可以在桌面做一個替身，方便雙擊。

### Mac 畫面上的按鈕

Mac 原生 App 沒有 Windows 那種首次啟動精靈。模型由安裝腳本下載。打開後：

- 左上角是「匯入音檔」。還沒有會議時，中間空白頁是「選擇音訊檔案」。也可以把音檔拖進視窗。
- 左下齒輪旁的文字是「本機設定」。裡面可以改會議資料夾、whisper.cpp、模型、執行緒，以及「進階：轉錄語言」。
- 左側有「接上 AI 助理」。還沒接上時，這個按鈕會比較醒目，畫面上方也會出現一句簡短提示，可以關掉。這一步可略過，不影響轉錄。
- 「本機設定」裡同樣有「接上 AI 助理」按鈕，不用再往下展開才找得到。

標題列顯示目前的語言設定（預設「自動偵測」）和模型名稱。上次 MCP 連線時間以這台 Mac 的本地時區顯示。經由 MCP 匯入或建立的會議會自動出現在左側清單，不必手動按重新整理；清單大約每 5 秒更新一次，會議資料夾有新增時也會再更新。

### 把助理接上這台 Mac

Meeting Desk 在這台電腦轉錄音檔。清洗逐字稿和製作筆記需要你自己的 AI 助理接手；程式本身不帶金鑰，也不會自行呼叫 AI。

按「接上 AI 助理」會顯示這台電腦的路徑。複製「給 AI 助理的一句話指令」貼給自己的助理，它會加入 MCP 設定、重新載入並呼叫唯讀的 `environment` 確認。也可複製「MCP 設定」自己貼。按「測試連線」可查看本機套件、啟動能力和最近連線。

有些助理每次呼叫工具都會關掉 MCP 連線。轉錄改由獨立背景程序繼續，連線中斷不會取消。下一次連線請用同一個 `job_id` 呼叫 `transcribe_status`。只有 `transcribe_cancel` 會取消。

以下是原始碼安裝的設定範例。若缺少 MCP 套件，App 會提供可複製的安裝指令。打包版請直接複製 App 產生的設定。把佔位路徑換成這台電腦上的專案路徑。Cursor 的 MCP 設定（`mcp.json`）加入：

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

Claude Desktop 的設定檔與 Cursor 使用同一種 `mcpServers` JSON。macOS 路徑是 `~/Library/Application Support/Claude/claude_desktop_config.json`，Windows 是 `%APPDATA%\Claude\claude_desktop_config.json`。

Claude Code 可把同一段 `mcpServers` 放進使用者設定 `~/.claude.json`，或專案裡的 `.mcp.json`。`cwd` 要填專案路徑。這是本機設定，不要把含有自己電腦路徑的檔案提交進 git。

Windows 請把執行檔路徑改成 `<專案路徑>\\.venv\\Scripts\\python.exe`。接好後，助理可以列出會議與待辦工作、讀取預覽、建立清洗或筆記交接、匯入結果。你可以把音檔拖入或附給助理。Mac App 按「匯入音檔」或「選擇音訊檔案」。Windows 網頁工作台按「一鍵轉錄」，選檔或拖入音檔後按「開始轉錄」。助理會定期查進度，完成後接著帶你清洗。

### Mac 解除安裝

1. 先關掉 Meeting Desk 視窗。若 Dock 上還有圖示，在圖示上按右鍵選「退出」。
2. 刪除專案資料夾（例如 `~/whisper-script`）。App 在這個資料夾的 `.local` 裡，會一起刪掉；不用另外到「應用程式」資料夾找。
3. whisper.cpp 和模型預設在 `~/whisper.cpp`，不在專案資料夾裡。問使用者要不要保留：還可能再安裝就留著；確定不要了再刪除整個 `~/whisper.cpp`。
4. 從助理的 MCP 設定移除 `meeting-desk` 這一筆即可，不要刪掉整個設定檔。Cursor 是 `mcp.json`，Codex 是 `config.toml`，Claude Desktop 是 `claude_desktop_config.json`，Claude Code 是 `~/.claude.json` 或專案 `.mcp.json`。
5. 會議錄音與逐字稿在會議資料夾（預設是家目錄的 `MeetingRecords`）。解除安裝不會刪它們。只有使用者明確要求時才刪。

助理若看得到音檔的本機絕對路徑（例如終端機拖曳貼上的路徑或 IDE 附件路徑），會還原外層引號與 `\ ` 等 shell 跳脫，直接用 `transcribe_start` 轉錄，無須你重打。若附件只有檔案內容、看不到路徑，MCP 只能讀這台電腦上的檔案；助理會用自己的檔案工具在設定的會議資料夾、`~/Downloads`、語音備忘錄匯出位置找最近音檔，列出候選請你選，支援確認框時會使用確認框。若仍找不到，請在 Finder 對檔案按右鍵、按住 Option，選「拷貝為路徑名稱」並貼上。

完成轉錄後，助理會主動問你要不要清洗。只有內建選項時，可直接選「不用提示詞／只順一次」清洗；有自訂提示詞時，也能選內建校字。支援確認按鈕的助理會跳出按鈕供你選擇；其他助理會用文字詢問。也可以略過清洗直接使用 TXT／SRT。助理完成清洗後，回到工作台按「匯入清洗工作結果」，或按「從本機 TXT 匯入」選擇本機清洗稿，再對照原稿確認。確認後，清洗稿就是完成的成果；會議記錄為選用。會議記錄可直接使用預設格式「讓 agent 依內容自己整理」，也可選內建或自訂格式，再按「準備會議記錄交接」。背景提示詞為選用，只補充專有名詞、人名對照或團隊習慣。自訂提示詞仍可在工作台建立及切換。每一步，助理都應說明已完成什麼、下一步為何需要，以及可選的做法。會議記錄不會自動發布。

不接 MCP 也可以：助理依照[工作檔契約](llm-job-contract.md)讀取 `.llm_jobs` 的 inbox，將結果寫到 outbox，再由 Meeting Desk 驗證匯入。請勿直接覆寫原稿或清洗稿。

`transcribe_start` 的 `language` 選填；不帶就沿用 Meeting Desk 目前設定（新安裝預設 `auto` 自動偵測），有帶只覆蓋這次轉錄。中文為主的中英夾雜會議若被誤判，請改選 `zh`。`environment` 顯示目前設定語言，`transcribe_status` 在 Whisper 有回報時顯示偵測語言，否則顯示這次使用的設定語言。

## 給 AI 助理：怎麼幫使用者選

轉錄前先呼叫 MCP `environment`，直接依下表給一個建議，不要請使用者研究模型與硬體。沒有 NVIDIA、GPU 套件已安裝、使用 Mac 或 Linux 時，不要呼叫 `open_settings(section=gpu)`，也不要請使用者去設定頁；直接建議 small（Windows 沒有 NVIDIA）或依現況開始轉錄（套件已安裝、Mac、Linux）。只有 NVIDIA 套件未安裝、下載中或損毀時，才呼叫唯讀的 `open_settings(section=gpu)`，轉述 `message`，請使用者按亮起來的地方。需要調整模型或執行緒時，仍可呼叫 `open_settings(section=model)` 或 `open_settings(section=threads)`。助理不會自行下載或儲存設定。

`open_settings` 在需要操作時，透過只限本機的控制通道找到正在執行的工作台；尚未開啟時會嘗試啟動，並保留提示等畫面出現。`section=gpu` 若被誤呼叫，而電腦沒有 NVIDIA、套件已安裝、使用 Mac 或 Linux，會直接回傳 `skipped=true` 與 `reason`，不開視窗；`message` 說明原因，`next_step` 請使用者直接開始轉錄。Mac 的 `reason` 是 `macos_metal`，Linux 是 `linux_cpu`，Windows 沒有 NVIDIA 是 `no_nvidia`，套件已安裝是 `already_installed`。`opened` 表示介面是否已連上，`focused` 表示是否成功送出聚焦要求，另有 `gpu.detected`、`gpu.package_status`、`gpu.downloading` 與 `recommended_model`。需要操作時，工作台將暫時標亮相關控制項。控制通道的 session 檔存於本機資料目錄，Unix 權限設為 0600；Windows 權限仍受使用者資料目錄的 ACL 限制。關閉服務時會清除 session 檔，失效的行程資訊不會使用。

| 偵測結果 | 建議 |
| --- | --- |
| Windows 有 NVIDIA，套件未安裝、下載中或損毀 | 呼叫 `open_settings(section=gpu)`；依畫面下載、等待或處理損毀，建議 medium。使用者拒絕下載時才改建議 small。 |
| Windows 有 NVIDIA，套件已安裝 | 不開設定頁，直接開始轉錄，建議 medium。 |
| Windows 沒有 NVIDIA，只能用 CPU | 使用 small。medium 沒有顯卡加速會明顯變慢；只有使用者明確很在意準確度且能等待時才改選 medium。 |
| Mac | 使用 medium；whisper-cli 自動用 Metal（Apple GPU），不用 CUDA 套件。 |
| Linux | 使用 CPU 轉錄，建議 medium；不用 CUDA 套件，也不要開啟 GPU 設定頁。 |

讀 `gpu.detected` 判斷有無 NVIDIA；`gpu.package_status` 是「未下載／已安裝／損毀」；`gpu.backend` 是目前設定下預計使用的後端，Mac 為 `metal`（與建議文字的 Metal 一致），Windows 為 `gpu` 或 `cpu`，Linux 為 `cpu`；`gpu.offer` 表示介面是否還會詢問下載。`recommended_model` 是依電腦選出的模型，`advice` 是可直接轉述的下一步。也要核對 `settings.model`、`settings.accelerator`（`auto`／`cpu`）、`settings.threads`（0 或空代表自動）與 `auto_threads`（自動值）。若模型或執行緒設定需要調整，可呼叫對應 section 的 `open_settings` 標亮欄位，清楚說明建議。

「自動使用 GPU」是建議預設：有 NVIDIA 且套件已安裝時用 GPU，否則用 CPU。「改用 CPU」會強制用 CPU，只有 GPU 不穩或對照速度時才改。執行緒建議留空，自動取邏輯核心數一半、最多 8；除非使用者明確要求，無須更動。small 約 488 MB、較快；medium 約 1.5 GB、中文較準，但約需兩倍時間。一般會議不要主動建議 tiny、base 或 large-v3。

GPU 套件從官方 whisper.cpp release 下載，約 736 MB，解壓後約 1.3 GB，下載前約需 2.1 GB 可用空間；存於 `%LOCALAPPDATA%\WhisperScript\accelerators\cuda\b5907\`。可在「環境與設定」下載或「移除套件」；轉錄中或下載中不能移除。下載可續傳並核對 SHA-256，不需另裝 CUDA Toolkit。多數情況照建議設定即可。

透過 MCP 只要把本機絕對路徑傳給 `transcribe_start(path=...)`；標題和時間由 Desk 推定，已儲存的模型、CPU／GPU 和執行緒設定保留。用戶端斷線不會取消進行中的轉錄，下一次連線用同一個 `job_id` 呼叫 `transcribe_status`；只有 `transcribe_cancel` 會取消。轉錄中用 `transcribe_status` 讀進度百分比、估計剩餘時間和這次的 `backend`；完成時 `files.raw` 與 `files.srt` 是可直接告訴使用者的 TXT／SRT 路徑；畫面進度文字也會顯示後端。`backend` 會是「GPU（NVIDIA CUDA）」、「CPU」、「Mac（Metal）」、「Linux（CPU）」或「GPU 失敗，已改用 CPU 完成」。最後一種表示結果仍可用，不必重跑；之後可建議更新 NVIDIA 驅動（CUDA 12.4 需 551.61 以上），或暫時在設定改用 CPU，不必重裝程式。若要核對執行紀錄，在「環境與設定」按「開啟 log 資料夾」，Windows 路徑是 `%LOCALAPPDATA%\WhisperScript\logs\`。stderr 需出現 `whisper_backend_init_gpu: using CUDA<數字> backend` 才算真的用 GPU；只有 `ggml_cuda_init: found … CUDA devices` 或 `use gpu = 1` 不夠。不要把逐字稿貼進聊天。

遇到空間不足，請使用者清出空間後重試；模型或套件都會先檢查空間。下載中斷就重新開啟續傳；SHA-256 驗證失敗或檔案不完整，移除後重新下載。會議根目錄若在 OneDrive 同步的「文件」裡，清理暫存可能被鎖住而顯示失敗，即使逐字稿已產生；建議改到非 OneDrive 路徑。「轉錄警告」表示同一句重複太多次，後段可能沒轉出來；請檢查並換模型或再轉一次，會議不會被標成失敗。SmartScreen 可先核對 SHA-256，再按「其他資訊」→「仍要執行」。其他錯誤請照畫面的白話下一步處理。

## 會議記錄格式

會議記錄格式由 `list_notes_formats` 列出，包含 `auto`、四份內建格式及本機自訂格式；自訂格式可由 `save_notes_format`／`delete_notes_format` 管理。`handoff` 指定 `summary: true` 時，可傳 `notes_format`；不傳即使用會議記住的格式，初始為 `auto`。notes job 的 `notes_format` 記錄 key、label、path、sha256，`agent_instruction` 也指出格式名稱與檔案。agent 應讀該檔案；`auto` 時先讀內容判斷會議類型，再整理有證據的決議、待辦、進度、阻礙與未解問題。`profile` 為選用背景，沒有時不妨礙建 job。舊 job 缺少 `notes_format` 視為 `auto`。

新增格式可先呼叫唯讀 `suggest_notes_format`（`selected` 為目前格式 key，預設 `auto`；`mode` 為 `create` 或 `update`；更新時傳 `edit_key`），取得可修改的 `name`、`key`、`description`。說明取自目前格式的正文，不含檔案標題。新增時，名稱變動可呼叫唯讀 `normalize_notes_format_key`（`value` 為名稱），取得安全且不重複的代號；中文名稱使用最小可用的 `format-N`。編輯時保留原代號，除非使用者手動修改。`save_notes_format` 必填 `label` 和 `description`，`key` 可省略或留空，後端會產生代號；非法字元會正規化，重複代號會加後綴，回傳最終 `format.key`。新增請傳 `mode: "create"`，確保不覆蓋既有格式；編輯請傳 `mode: "update"` 與 `original_key`，若代號變動會先存新格式，再刪除舊格式。未帶 `mode` 的舊呼叫保留以相同合法代號更新既有自訂格式的行為。

## 建立與搬移自己的提示詞

在網頁工作台按「提示詞」，可以查看提示詞數量與實際目錄。沒有提示詞時，工作台會提供「用範例開始」「從舊電腦匯入」「自己在資料夾新增」三個選項。範例是通用的清洗指示；建立後請開啟提示詞資料夾，用文字編輯器改寫內容，再按「重新整理提示詞」。新建 Markdown 建議以完整的 `---` front matter 開頭，包含 `key` 與 `title`；舊版沒有 front matter 或開頭區塊未結束的筆記也可搬移，會比照 App 以檔名作 key 與標題並補上欄位。搬移使用的 key 限 1–64 個字元，可用 Unicode 字母與數字（含中日韓文字）、空白、底線或連字號，保留原本大小寫及寫法。不可含路徑分隔符號、控制字元或 Windows 禁用字元；開頭或結尾不可有空白或句點，也不可為 `..`。`new`、`con`、`prn`、`aux`、`nul`、`com1`–`com9`、`lpt1`–`lpt9` 不分大小寫皆不接受。撞名以 NFC 正規化後的大小寫折疊結果比對；另存新名稱也遵守 64 字元上限。

提示詞目錄由 `default_prompt_notes_dir()` 決定：macOS 開發版預設是 repo 的 `.local/prompt_notes/`；macOS 打包版是 `~/Library/Application Support/Meeting Desk/prompt_notes/`；Windows 開發版與打包版預設是 `%LOCALAPPDATA%/WhisperScript/prompt_notes/`（未設定該環境變數時使用使用者的 `AppData/Local`）。Linux 預設是 repo 的 `.local/prompt_notes/`。開發版可用 `PROMPT_NOTES_DIR` 或 `WHISPER_SCRIPT_DATA_DIR` 覆寫；打包版使用應用程式資料目錄。請以介面顯示的實際路徑為準。

換電腦前按「預覽匯出」，輸入尚未存在的 zip 絕對路徑。預覽會掃描移除同步欄位後實際寫進 zip 的 front matter 與內文，列出含 Notion 連結或頁面 ID、疑似金鑰或 token、本機絕對路徑的提示詞、類別與次數，不顯示敏感片段。可選「仍要匯出全部」或「排除這些提示詞後匯出」；確認後才寫檔。提示詞內容改變時須重新預覽，不會自動改寫內文。每份以 `<key>.md` 扁平存放，另有 `manifest.json`：`format_version: 1`、UTC `exported_at`、`files` 陣列（各筆 `name` 與 `sha256`）。匯出會移除 front matter 的 `source`、`page_id`、`synced_at`，因為這些欄位是舊電腦的同步來源與時間，不適用新電腦；其餘欄位與內文保留。不含同步清單、環境設定或憑證；無法安全處理的檔案會略過並回報原因。檔案只會存在你的電腦，不會自動上傳；內容可能仍含內部用語，分享前請自行檢查。

新電腦按「匯入」，輸入 zip 或含 `.md` 的資料夾絕對路徑，先看新增、衝突、無效項目與原因，確認後才套用。預設跳過重複 key 與既有檔名，絕不覆蓋；勾選「衝突時另存新名稱」會依序使用 `<key>-2`、`-3` 等，並同步改寫 front matter 與檔名（過長時縮短原 key，維持 64 字元上限）。匯入後移除同步來源欄位並設定 `source: imported`。只接受扁平一般檔案，不跟隨符號連結；最多 200 份提示詞、單檔 256 KB、總量 8 MB，檔案須為 UTF-8；若提供 manifest，會驗證清單與 sha256。

CLI 與網頁共用以下 action；完整參數與回傳欄位可用 `help` 查詢：

- `prompts_info`：回傳目錄 `path` 與數量 `count`，不建立目錄。
- `create_prompt_template`：建立 `my-prompt.md`，重名時使用 `my-prompt-2.md` 等。
- `open_prompts_dir`：建立並開啟提示詞目錄。
- `export_prompts`：必要參數 `destination`（zip 的絕對路徑），`dry_run` 預設 `true`；先預覽 `warnings`、`skipped` 與 `preview_token`，再帶 token 與 `dry_run: false` 套用。`on_warning` 可選 `all`（預設）或 `exclude`，切換後須重新預覽。已存在的目的地會拒絕。
- `import_prompts`：必要參數 `source`（zip 或目錄絕對路徑）；`dry_run` 預設 `true`，`on_conflict` 預設 `skip`，可選 `rename`。先預覽取得 `preview_token`，再以相同來源、選項及該 token 呼叫 `dry_run: false`。來源或匯入計畫改變時必須重新預覽；無效項目不匯入。

這五個 action 刻意不加入 MCP 工具或其 help，避免 agent 任意讀寫使用者的本機檔案。請由使用者在網頁或 CLI 明確指定搬移路徑。

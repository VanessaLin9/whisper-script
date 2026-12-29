# 開發者說明

# Whisper Script Collection｜Whisper 會議轉錄工具

這是一套以 [whisper.cpp](https://github.com/ggml-org/whisper.cpp) 為核心、針對 macOS 設計的會議錄音與轉錄腳本。

原生 **Meeting Desk** GUI 預設使用多語言 `medium`、自動偵測語言（`auto`）；中文為主的中英夾雜會議若被誤判，可在進階設定改選中文。既有 CLI 的 `.env.example` 仍以 `small` 為預設。請勿改用 `.en` 模型；它們是英文專用模型，無法可靠處理中文。

## 本機 GUI：Meeting Desk

### 一鍵轉錄端到端驗證

從 repo 根目錄執行 `python3 packaging/e2e_one_click.py --mode web --whisper-root ~/whisper.cpp --model base`；MCP 可用已安裝 `requirements-mcp.txt` 的 Python 執行同一腳本，改為 `--mode mcp` 或 `--mode both`。腳本即時合成短音檔，使用臨時設定與會議目錄，結束後清除；也可用 `--audio PATH` 指定測試音檔。Windows CI 以 `--exe` 指向已安裝的 Web 執行檔、`--model-file` 複製測試模型、`--bundle-dir` 指向安裝目錄，MCP 則由 repo 原始碼啟動。需要時可指定 `--whisper-cli`、`--ffmpeg`、`--ffprobe` 或 `--mcp-python`（僅指定 server Python）。此腳本涵蓋 HTTP 音檔上傳，無法操作原生選檔對話框或真實拖放。

Windows 與 Mac 瀏覽器也可從 repo 根目錄執行 `python3 -m src.web_ui`，開啟 **Meeting Desk 本機網頁介面**。它只監聽 `127.0.0.1`，每次啟動產生新的驗證網址；請使用終端機顯示的完整網址，勿轉傳。音檔與清洗稿需輸入本機絕對路徑，網頁不會上傳檔案。可在網頁查看會議與 LLM 工作、轉錄與取消、預覽和人工訂正、交接與匯入、檢查環境與調整設定。Mac 原生 App 仍是 Mac 上的主要介面。

若想在沒有瀏覽器網址列的獨立視窗使用，先安裝選用依賴 `python3 -m pip install -r requirements-webview.txt`，再從 repo 根目錄執行 `python3 -m src.web_ui --app`。關閉視窗會停止本機伺服器；未安裝此依賴時，原本的瀏覽器模式仍可使用。網頁版的「資料夾位置」可複製路徑並貼到檔案管理員開啟。

若要讓 AI 助理接手清洗與筆記，請看[接上 AI 助理](agent-guide.md)。MCP 是選用工具，不影響本機轉錄。

在 Finder 雙擊根目錄的 **`開啟 Meeting Desk.command`**。第一次會以系統 Swift 編譯原生 App；後續直接啟動。需要 macOS 14+、Xcode Command Line Tools、Python 3.10+，以及原有 FFmpeg / whisper.cpp 環境，不需額外 Python GUI 套件。

1. 從語音備忘錄拖出音檔，再拖進 App（或按「匯入音檔」選檔）。不必先放到 `Transcripts`。
2. 確認會議名稱與錄音時間。工具保存原始音檔副本，來源不移動、不刪除；同一錄音檔即使改名或換時間也不會再建一場，同名會議也不覆寫。
3. 按「轉錄並整理」。Meeting Desk 預設依硬體建議模型 + `auto` 自動偵測語言，輸出 TXT / SRT / JSON，再做 deterministic 預清洗。繁體校正留到 LLM 清洗，不改寫 raw ASR。
4. 選「不用提示詞／只順一次（內建校字）」或自訂提示詞，按「清洗」。沒有自訂提示詞時會自動選內建選項。工具在會議資料根目錄的 `.llm_jobs/inbox` 建立小份 job JSON（路徑與 hash），並依 SRT 把長會議切成約 10 分鐘的核心區段。剪貼簿只放 job 路徑。沒有可解析的 SRT 會停止，不會把整份逐字稿貼進聊天。
5. Agent 把清洗稿與 result JSON 寫入 `.llm_jobs/outbox` 後，按「匯入清洗工作結果」。工具核對 job、來源 hash 與輸出 hash。縮短超過 20% 會擋下。已有清洗稿時，只要重新建立清洗工作，仍可匯入新版結果。
6. 切換原始／預清洗／清洗稿檢查內容，再按「已檢查，確認清洗稿」。之後可選會議記錄格式（預設由 agent 依內容整理）與選用的背景提示詞，建立會議記錄工作。內建格式位於 `src/notes_formats/`；自訂格式位於設定目錄的 `notes_formats/`，使用 `WHISPER_SCRIPT_CONFIG_DIR` 可指定測試位置。匯入的是 coverage map 與草稿，不會改寫清洗稿，也不會發布 Notion。

左側會列出既有會議；失敗與取消後可回同一場會議續跑。舊 cleaned 檔不會自動算完成：轉錄整理完成後，可按「從本機 TXT 匯入」選擇既有 cleaned TXT，再做內容確認；不會重寫檔案。

**人工訂正與改名：** 點會議名稱旁的鉛筆即可改名。各逐字稿分頁的「編輯文字」可修正內容，原始／預清洗稿的修改會另存為「人工訂正」分頁，後續 LLM 使用最新訂正版。清洗稿修改後需重新確認。每次儲存保留舊版；取消或退出時會提醒未儲存的修改。時間軸以逐段字幕編輯，**序號與時間碼固定，只有文字可修改**；字幕與 TXT 分開保存，不自動互相改寫。新交接包包含訂正 TXT 與時間軸參考。

設定頁可調整會議資料夾、whisper.cpp 路徑、模型、語言與執行緒，保存至 gitignored `.local/desktop_settings.json`。預設沿用 `.env` 的資料根目錄；Meeting Desk 模型依硬體推薦（Mac 為 medium），語言預設 `auto`。所選模型須已存在於 whisper.cpp 的 models 資料夾。切換模型只影響之後的新轉錄；切換資料根目錄只切換清單，不移動舊資料。

編譯結果位於 `.local/Meeting Desk.app`，可將它拖到 Dock 保留。這是綁定本機 repo / Python 路徑的 App，不是可攜式安裝包；搬移 repo 後重新執行 `bash scripts/build-desktop.sh`。

實作與狀態契約見 [desktop-gui.md](desktop-gui.md)。此版先以語音備忘錄／音檔匯入為主；內建錄音、Drive GUI、LLM API 和 Notion 發布尚未接入原生介面。

## 功能

- 使用 macOS AVFoundation 錄製會議，停止後自動轉錄
- 將既有本機音訊正規化為 16 kHz 單聲道 WAV 後轉錄
- 接受 **公開 Google Drive 連結**，下載後寫入 meeting workspace 再本機轉錄（無需 GUI／OAuth）
- 預設輸出 **TXT、SRT、JSON**（VTT 為 opt-in）
- 使用 `.env` 管理 whisper.cpp、輸出目錄、語言及模型設定
- 使用 `setup.py check` 做唯讀環境檢查
- 使用 `setup.py install` 編譯 whisper.cpp、下載模型並準備環境

## 新電腦安裝流程

### 1. 安裝基本工具

請先安裝 [Homebrew](https://brew.sh/)；若已安裝可跳過。

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

安裝 Git 與 CMake：

```bash
brew install git cmake
```

### 2. Clone whisper.cpp

本專案不包含 whisper.cpp 本體，請另外 clone：

```bash
git clone https://github.com/ggml-org/whisper.cpp.git ~/whisper.cpp
```

### 3. 建立本機設定

在本專案根目錄執行：

```bash
cp .env.example .env
```

編輯 `.env`，確認 `WHISPER_ROOT` 指向剛才 clone 的 whisper.cpp：

```bash
WHISPER_ROOT=$HOME/whisper.cpp
```

`.env` 只供本機使用，已被 Git 忽略，不應 commit。

### 4. 檢查環境

```bash
python3 setup.py check
```

`check` 是唯讀操作，不會安裝套件、編譯程式、下載模型或建立輸出目錄。它會檢查：

- Git、CMake、FFmpeg
- `WHISPER_ROOT` 與 whisper.cpp
- `whisper-cli`
- 設定的多語言模型（預設為 `small`）
- 錄音、逐字稿及 log 目錄

第一次執行時看到部分項目尚未就緒是正常的。

### 5. 執行安裝

```bash
python3 setup.py install
```

`install` 會：

- 在 macOS 上透過 Homebrew 安裝缺少的 FFmpeg
- 編譯 `WHISPER_ROOT` 中的 whisper.cpp
- 依 `PREFERRED_MODEL` 下載多語言模型（預設只下載 `small`）
- 建立錄音、逐字稿與 log 目錄

這個步驟會連線網路，且可能需要一段時間。

### 6. 再次驗證

```bash
python3 setup.py check
```

準備完成時，Git、CMake、FFmpeg、whisper.cpp、`whisper-cli` 和 `model small` 應全部顯示成功。

## 設定

`.env.example` 的預設設定如下：

```bash
# 必填：whisper.cpp clone 的位置
WHISPER_ROOT=$HOME/whisper.cpp

# 輸出目錄
MEETING_RECORDS_DIR=$HOME/MeetingRecords
TRANSCRIPTS_DIR=$HOME/MeetingRecords/Transcripts

# macOS AVFoundation 麥克風裝置
MIC_DEVICE=:0

# 即時錄音的 raw capture 設定；轉錄前會另產生 16 kHz mono 副本
RECORDING_SAMPLE_RATE=48000
RECORDING_CHANNELS=1

# 中文為主、可夾雜英文的多語言轉錄
DEFAULT_LANGUAGE="zh"
PREFERRED_MODEL="small"

# 選填；未設定時自動偵測 CPU logical cores
# THREADS=8
```

模型名稱與語言是兩個不同設定：

- `PREFERRED_MODEL="small"` 對應 `ggml-small.bin` 多語言模型
- `DEFAULT_LANGUAGE="zh"` 只用於命令列轉寫／錄音流程，告訴 Whisper 會議主要是中文；Meeting Desk 使用獨立設定，新安裝預設 `auto`
- 不要寫成 `small.zh`，whisper.cpp 沒有這個模型
- 不要使用 `small.en`，它是英文專用模型

列出 macOS 可用錄音裝置：

```bash
ffmpeg -f avfoundation -list_devices true -i ""
```

如果內建麥克風不是 `:0`，請依輸出結果調整 `MIC_DEVICE`。

## Meeting workspace 與產物

每次本機音訊或 Drive 流程成功後，會在 `MEETING_RECORDS_DIR`（或 CLI 指定的 `--output-root`）下建立：

```text
YYYY-MM-DD_HHMM_<safe-stem>/
├── source_meta.json
├── <safe-stem>.<ext>                 # 即時錄音／managed 來源的 raw 音檔
├── <safe-stem>_norm16k.wav           # normalize 開啟時
├── <safe-stem>_transcription.txt
├── <safe-stem>_transcription.srt
└── <safe-stem>_transcription.json
# + .vtt 僅在明確要求 VTT 時
```

來源 ownership：

- **本機音訊（local reference）**：不複製、不移動原始檔；Core 直接讀取原路徑；`retained_in_workspace=false`
- **即時錄音（record-meeting.sh）**：先以 `RECORDING_SAMPLE_RATE` 保存 raw PCM WAV，再複製到 meeting workspace；Core 從 workspace raw 音檔衍生 normalized input；`retained_in_workspace=true`
- **公開 Drive 下載（managed download）**：下載後安全寫入 workspace，原始音檔與 raw transcript 會保留；`retained_in_workspace=true`
- 輸出衝突採 **fail closed**：既有 audio／artifacts 不會被覆寫

預設 artifacts 為 TXT + SRT + JSON；VTT 需額外加入（例如 `--outputs txt,srt,json,vtt`）。

## 使用方式

### 即時錄音並在結束後轉錄

```bash
./scripts/record-meeting.sh
```

按 `Ctrl+C` 停止錄音，腳本會接著執行轉錄。

啟動時會顯示來源選單：**麥克風／系統音／系統音＋麥克風**；直接 Enter 採用
`.env` 的 `RECORDING_SOURCE`（未設定則為 `mic`）。非互動執行直接使用此設定。
來源由使用者決定，不依當下是否有聲音、是否戴耳機或會議是否開始自動判斷，也不會自動切換來源。
可以提早開始錄，開頭的安靜會保留在會議時間軸。

- `mic`：維持 FFmpeg AVFoundation 與 `MIC_DEVICE` 設定；戴耳機時不會直接錄到遠端聲音。
- `system`：Swift／ScreenCaptureKit 錄整個系統輸出音（含其他 App 的通知或音樂），不安裝虛擬音效卡、不保存畫面。
- `both`：同時錄系統音和麥克風，保留兩路原始 WAV，另產生混音主檔供現有 Whisper 流程使用。
  麥克風預設使用 macOS 目前預設輸入；可用 `RECORDING_MIC_DEVICE_ID` 固定裝置，與 FFmpeg 的 `MIC_DEVICE=:0` 不同。

原生錄音需 macOS 14+、Xcode Command Line Tools；首次或原始碼更新時自動建置到
`.local/recorder/meeting-recorder`。也可以先執行：

```bash
bash scripts/build-recorder.sh
.local/recorder/meeting-recorder --list-microphones
```

第一次選 `system`／`both` 時，請在「系統設定 → 隱私權與安全性 → 螢幕與系統錄音」
允許啟動錄音的終端機／Meeting Recorder。這個權限用於音訊擷取，本工具不保存螢幕畫面。
`both` 另需「麥克風」權限。授權後若仍失敗，退出並重新開啟終端機再試。
拒絕權限或指定裝置不存在時會停止，不會偷偷改錄其他來源。建議首次先做短錄音並回聽。

停止時會等工具關閉 WAV，再建立 workspace、保留 raw 並自動轉錄。
新原生模式在停止後檢查整段實際 PCM：每路至少 0.1 秒、峰值至少 4/32768；
不是要求開始時就有聲音。整路靜音、空檔或損壞時不啟動轉錄，保留暫存與 log。
這是基本有效性檢查，不能保證人聲清晰或排除只有底噪；請回聽確認。
若整場不打算說話，可選 `system`，避免 `both` 的麥克風全靜音檢查。

兩路原始軌保存為 `<stem>_system.wav`、`<stem>_microphone.wav`，主檔為 `<stem>.wav`；
`source_meta.json.recording` 記錄來源、軌道、音量統計與台北時區的開始時間。
`RECORDING_SYSTEM_GAIN`、`RECORDING_MIC_GAIN` 是混音相對權重（預設各 1，範圍大於 0、至多 10），
不修改原始軌；聽感不平衡時可調整。成功才刪除本次 `.incoming` 檔案，失敗則保留供重試。
程序收到 SIGTERM 時 shell 只保留錄音，不啟動轉錄；強制關閉或斷電可能仍造成 WAV header 未完成。
系統音不綁定耳機輸出裝置；若擷取錯誤或所選麥克風斷線，會提示並停止保留已錄內容。
AirPods 切換、權限歸屬及長時間雙路同步仍需實機驗收，第一階段不提供 Desk 按鈕或音量表。


麥克風擷取與 Ctrl+C 仍由 shell 負責；轉錄已委派給共用 `src.transcription` core。腳本現在先以 48 kHz（可由 `.env` 調整）錄製 raw PCM WAV，接著建立 timestamped meeting workspace，將 raw 音檔保留在 workspace，並由共用 core 產生 16 kHz mono normalized WAV、TXT、SRT 與 JSON。成功後只會清理本次執行的 `.incoming` 暫存副本；失敗時保留暫存音檔與 log 供重試。

### 轉錄既有本機音訊

```bash
./scripts/transcribe-english.sh
```

依提示輸入或拖入音訊路徑。雖然檔名仍保留舊名稱 `transcribe-english.sh`，目前程式已使用多語言模型，預設以中文為主要語言。

若要做 ASR 詞彙提示，可在 `.env` 暫時設定短的 `WHISPER_PROMPT`；它會傳給 whisper.cpp 的 `--prompt`，只應放語境與專有名詞，不要放完整清洗規則或祈使句。啟用前先和同一音檔的無提示詞結果比較，確認沒有回聲或重複。

腳本會先確認會議時間（檔名中的 `YYYY-MM-DD_HHMM`、metadata、檔案時間或手動輸入），再透過 Output Manager 建立 meeting workspace。

**原始錄音不會被複製、移動或改名。** Core 以 reference 方式讀取原檔；資料夾名稱含時間前綴，artifact 檔名使用 `<safe-stem>`（不再重複加時間前綴）：

```text
MeetingRecords/
└── 2026-07-17_1500_<safe-stem>/
    ├── source_meta.json
    ├── <safe-stem>_norm16k.wav
    ├── <safe-stem>_transcription.txt
    ├── <safe-stem>_transcription.srt
    └── <safe-stem>_transcription.json
```

若輸出產物已存在，腳本會停止而不是靜默覆蓋。

### 公開 Google Drive 連結（Phase 1 CLI）

僅支援 **公開** sharing link（不做 Google OAuth）。下載失敗會 bounded retry 後停止，且不會啟動轉錄。

```bash
PYTHONPATH=. python3 -m src.workflow \
  "https://drive.google.com/file/d/<FILE_ID>/view?usp=sharing" \
  --output-root "$HOME/MeetingRecords" \
  --language zh \
  --model small \
  --model-path "$HOME/whisper.cpp/models/ggml-small.bin" \
  --whisper-cli "$HOME/whisper.cpp/build/bin/whisper-cli" \
  --threads 8
```

也可用 `--url` 代替 positional URL。成功時 stdout 會列出 workspace、raw audio、raw transcript 與各 artifact 路徑；進度與錯誤寫入 stderr。

機器可讀輸出（stdout 僅最終 JSON；進度仍在 stderr）：

```bash
PYTHONPATH=. python3 -m src.workflow \
  --url "https://drive.google.com/file/d/<FILE_ID>/view" \
  --output-root "$HOME/MeetingRecords" \
  --language zh \
  --model small \
  --model-path "$HOME/whisper.cpp/models/ggml-small.bin" \
  --whisper-cli "$HOME/whisper.cpp/build/bin/whisper-cli" \
  --threads 8 \
  --json
```

成功 JSON 含 `ok`、`workspace_dir`、`raw_audio_path`、`raw_transcript_path`、`artifacts` 等欄位；失敗時 `ok=false` 並帶 `stage`／`message`，exit code 非 0。

可選參數：

- `--outputs txt,srt,json`（預設；可加 `vtt`；workflow 會確保保留 TXT）
- `--meeting-time 2026-07-18T12:34:00+08:00`
- `--no-normalize` / `--no-keep-normalized`
- `--quiet-progress`

此流程需要可連線下載公開 Drive 檔案，並使用本機 whisper 模型；離線 CI 以 fake downloader／fake core 覆蓋，端到端真人驗證請在本機對公開測試檔執行上述命令。

### 轉錄已切割的音訊片段

若資料夾中已有 `segment_001.wav`、`segment_002.wav` 等檔案：

```bash
./scripts/multi-lang.sh /path/to/segments_folder
```

結果會寫入該資料夾下的 `transcripts/`（legacy `segment_NNN.txt/.srt`）。逐段轉錄已委派給共用 `src.transcription` core（TXT + SRT、不做二次 normalize）；segment 發現／排序、partial success 與 `failed_segments.log` 仍由 shell 負責。此流程尚未改用 meeting workspace。

### 準備逐字稿供 LLM 清洗

先以 deterministic preparer 整理 Whisper 的碎片行，再把 `_prepared.txt` 交給 LLM 做語意級清洗：

```bash
python3 -m src.postprocessing.preparer \
  /path/to/meeting_transcription.txt
```

### 互動式會議 Pipeline controller

修改 pipeline 前，先閱讀 [`docs/工作契約流程.md`](工作契約流程.md)。它定義每個 stage 的輸入/輸出、不可覆蓋的原始產物、state 欄位、Notion 交接與未來 API adapter 的接入界線。

會議記錄的格式、議題 coverage、決策／提案分類、owner 證據規則與未來 LLM prompt JSON 契約，另見 [`docs/meeting-summary-spec.md`](meeting-summary-spec.md)。

使用 controller 依序選擇會議、提示詞與流程。第一版會執行 deterministic 預清洗，並在會議資料夾寫入可重試的 pipeline state；語意清洗與 Notion 寫入仍交由 `clean-meeting-transcripts` 與 `standup-worklog` skill，避免 script 自行猜測內容或未確認就寫入 Notion。

```bash
PYTHONPATH=. python3 -m src.meeting_pipeline
```

也可用參數跳過互動選擇：

```bash
PYTHONPATH=. python3 -m src.meeting_pipeline \
  --date 2026-08-06 \
  --meeting 11 \
  --prompt-profile example \
  --mode full \
  --yes
```

提示詞選項由本機筆記決定；沒有筆記時，pipeline 只顯示 `new`（尚未建立）。流程選項為：

- `full`：預清洗，接著交接給清洗與 Notion skills
- `preclean`：只執行預清洗
- `handoff`：不預清洗，只產生交接 state

輸出會寫在該會議資料夾的 `<stem>_pipeline_state.json`。已有 state 時預設 fail closed，確認要刷新才加 `--force-state`。

### 私有提示詞筆記同步

提示詞的完整內容與 domain 詞彙不放在 repository。請先閱讀
[`docs/meeting-pipeline-maintenance.md`](meeting-pipeline-maintenance.md)，先複製範例清單到不追蹤的本機設定，再填入自己的資料並同步：

```bash
mkdir -p .local
cp config/prompt_sources.example.json .local/prompt_sources.json
```

本機清單含 `key`、`title`、`page_id`、`filename`；筆記 front matter 含 `key`、`title`、`page_id`、`synced_at`。同步指令：

```bash
export NOTION_TOKEN='***'
PYTHONPATH=. python3 scripts/sync_prompt_notes.py
```

同步結果位於 gitignored 的 `.local/prompt_notes/`。下次啟動 meeting pipeline 時，提示詞選單會使用本機 Markdown front matter 的 `title` 顯示；即使沒有自訂筆記，Desk 仍提供內建校字選項並可清洗交接；自訂提示詞同步後也仍可切換使用。完整 prompt 檔案不可提交到 GitHub。

從舊版升級時，先在自己的 Mac 上確認筆記目錄，再執行一次性遷移；工具會先備份筆記，只建立缺少的本機清單，並只補上缺少的 `key`、`title` 欄位。可重複執行，不會覆寫已有清單：

```bash
python3 scripts/migrate_prompt_sources.py --old-ref fa04721
```

遷移完成後，請在本機比對筆記檔名、front matter 與正文雜湊，再啟動 Desk 確認提示詞選單。實際同步須由使用者決定是否執行。

預設輸出 `<stem>_prepared.txt` 與對應的 `.manifest.json`。這一步只正規化空白、移除相鄰且完全相同的片段，並將碎片組成定長段落；不修正術語、不猜測句意，也不覆寫來源。若輸出已存在會 fail closed；確認後可用 `--force` 明確取代。可用 `--paragraph-chars 320` 調整段落目標長度。

## 疑難排解

### `.env` 找不到

請確認命令是在專案根目錄執行，並建立本機設定：

```bash
cp .env.example .env
```

### whisper.cpp 找不到

確認 `.env` 的 `WHISPER_ROOT` 是完整的 whisper.cpp repo，且其中存在 `CMakeLists.txt`：

```bash
python3 setup.py check
```

### FFmpeg、whisper-cli 或模型缺少

先查看檢查結果：

```bash
python3 setup.py check
```

再由專案安裝流程處理：

```bash
python3 setup.py install
```

請保留終端完整錯誤訊息，以便判斷失敗發生在 Homebrew、CMake 或模型下載階段。

### 錄音檔為空或無法錄音

- 到 macOS「系統設定 → 隱私權與安全性 → 麥克風」允許 Terminal 使用麥克風
- 使用 FFmpeg 列出裝置並修正 `.env` 中的 `MIC_DEVICE`
- 查看 `MEETING_RECORDS_DIR` 中對應的 `ffmpeg_*.log`

### Drive 下載失敗

- 確認連結為公開分享（anyone with the link）
- 檢查 stderr 的 `stage=download` 訊息（permission／404／timeout／HTML）
- 網路失敗會 bounded retry；失敗後不會開始轉錄，也不會覆寫既有 meeting 資料

### 輸出衝突

若同名 workspace／artifact 已存在，流程會 fail closed 並回報 `workspace` 或 core 的 conflict stage，不會覆寫既有 raw audio／transcript。

## 測試

離線 regression tests（不使用網路、麥克風、真實模型、剪貼簿或 Finder）：

```bash
bash tests/run_tests.sh
```

涵蓋 Output Manager、Drive downloader、cancellation contract、Phase 1 workflow／CLI、transcription core，以及既有 shell wrapper 行為。

### Cancellation（backend）

`src/common` 提供 thread-safe `CancellationController`／`CancellationToken` 與 typed `OperationCancelled`（獨立 terminal outcome，不是一般 failure）。
`PublicDriveDownloader.download(..., cancellation=token)` 可選；未傳 token 時行為與既有 API 相同。取消會在 request／redirect／confirmation／retry／chunk 邊界檢查，並清除尚未 commit 的 partial temp（不會當成可重試的 network error）。

Transcription core／subprocess runners 同樣接受 optional token：取消時對 child process 採 terminate → bounded wait → kill → reap（macOS 使用 process group），並清除本次 partial normalize／transcript artifacts，但永不刪除 source／已持久化的 raw audio。`DriveTranscribeWorkflow.run(..., cancellation=token)` 會把 token 傳到 download 與 core，並以 exactly one `WorkflowCancelled`（含 stage、workspace、retained paths）作為 terminal outcome；success 已提交後的 cancel 為 no-op。

## 專案結構

```text
whisper-script/
├── .env.example
├── README.md
├── env_loader.py
├── setup.py
├── cli.py                      # legacy entry (not Phase 1 Drive CLI)
├── scripts/
│   ├── lib/common.sh
│   ├── organize_recording.py
│   ├── record-meeting.sh
│   ├── transcribe-english.sh   # local audio → workspace → core
│   └── multi-lang.sh
├── tests/
│   └── run_tests.sh
├── pipelines/
│   └── multilang_batch.py      # not migrated in Phase 1
└── src/
    ├── common/                 # shared cancellation contract
    ├── drive/                  # public Drive URL adapter + downloader
    ├── output_manager/         # meeting workspace + ownership policy
    ├── workflow/               # Phase 1 Drive→workspace→transcribe + CLI
    ├── transcription/          # reusable local single-file core
    ├── preprocessing/
    │   └── audio_splitter.py
    └── postprocessing/
        └── cleaner.py
```

## 平台相關設定

首次安裝引導及「環境與設定」共用 `agent_connection` 唯讀 action。它回傳本機 MCP JSON、給助理的指令、安裝指令、路徑與啟動檢查及最近七日的 MCP 呼叫時間。Web 的 `/api/agent-connection` 使用原有本機 token 驗證。Mac 原生 App 在尚未接上時，左側「接上 AI 助理」與畫面提示會引導設定；已有 `desktop_settings.json` 時不會再走首次精靈，略過不影響轉錄。最近呼叫只在設定目錄的 `mcp-last-seen.json` 記 UTC 時間，不含會議內容；Mac 畫面再以本地時區顯示。

原始碼模式使用 `.venv` 的 Python（不存在時用目前 Python）與 `-m src.mcp_server`；打包版使用安裝程式的 `--mcp-server` 入口，`--check-mcp` 短暫檢查啟動能力。打包建置環境須安裝 `requirements-mcp.txt` 並收集 MCP 模組。Web 首次精靈的接線步驟在模型與資料夾後，`setup/complete` 在略過或完成此步時才儲存設定。

Python 平台邊界集中在 `src/platform_support.py`，包含跨平台檔案鎖、預設路徑、執行檔查找、剪貼簿與檔案管理器指令。macOS 的 `desktop_settings.json` 與提示詞筆記預設仍位於 repo 的 `.local/`；Windows 預設分別使用 `%APPDATA%/WhisperScript` 與 `%LOCALAPPDATA%/WhisperScript`。

臺北時間優先使用系統 IANA 時區資料；Windows Python 若缺少該資料，會改用固定 UTC+8，無須安裝 `tzdata`。取消程序時也會在 Windows 使用程序 API 強制結束，避免依賴 POSIX 專用訊號。

可用環境變數如下：

- `WHISPER_SCRIPT_CONFIG_DIR`：覆寫 desktop 設定目錄。
- `WHISPER_SCRIPT_DATA_DIR`：覆寫平台資料目錄（包含 `prompt_notes`）。
- `MEETING_RECORDS_DIR`、`WHISPER_ROOT`、`PROMPT_NOTES_DIR`：既有設定，維持優先使用。
- `WHISPER_CLI`、`FFMPEG`、`FFPROBE`：明確指定執行檔路徑。

執行檔查找順序是明確設定、`PATH`、既有預設位置；Windows 會額外查找 `whisper-cli.exe` 與 `build/bin/Release/whisper-cli.exe`。Windows 剪貼簿使用 `clip` 並以 UTF-16LE 傳送文字；顯示檔案使用 `explorer /select,`。

Windows 開發模式的 `.env` 路徑請用正斜線（例如 `C:/資料夾/MeetingRecords`），或將反斜線路徑包在單引號內（例如 `'C:\資料夾\MeetingRecords'`）。未加引號的反斜線會依現有解析規則當成跳脫字元。

## License

Open source — 可自由用於個人或專業的會議轉錄工作流程。

## 開發者公開規範

提交前請遵守 [AGENTS.md](../AGENTS.md) 的「不可公開的資訊」規範；提示詞與頁面識別資訊只放在不追蹤的本機設定。


## Windows 建置與發佈

GitHub Actions 的「Windows 建置」可手動觸發。手動建置只保留 14 天 artifact；推送 `vX.Y.Z` tag 後才會建立 Release 草稿，需由擁有者檢查檔案與雜湊後自行發布。建置相依在 `packaging/dependencies.json` 的 `windows_build` 固定網址與 SHA-256，包含僅供 CI 使用的 tiny 模型及同版 whisper.cpp 真人語音樣本。FFmpeg-Builds 可能清除舊 autobuild tag，微軟固定 WebView2 檔案網址也可能失效；失效時 workflow 會失敗，須以一次 PR 同時更新網址和 SHA-256，並在 PR 說明寫明來源。

Windows CI 執行 `test_repo_hygiene.py`、`test_platform_support.py`、`test_packaging.py`、`test_model_download.py`、`test_web_ui.py`、`test_desktop_service.py`、`test_subprocess_runner.py`、`test_windows_build.py`、`test_doc_links.py`。Bash 與 macOS 原生測試只在本機完整測試流程執行。Inno Setup 的 `[Files]` 僅從已檢查的 onedir 資料夾遞迴複製；`installer-files.txt` 是該來源資料夾的完整清單，編譯後再次檢查並上傳。Inno Setup 不提供安裝檔 payload 的獨立內容清單，因此以來源目錄與 `[Files]` 規則比對。手動版的顯示版本為 `0.0.0-dev-<短 commit>`，安裝檔數字版本為 `0.0.0`。

無畫面煙霧測試在 CI 下載並核對固定版本的公開真人語音樣本 `jfk.wav`，經原始碼 DesktopService 匯入後，明確指定打包目錄內的 ffmpeg 與 whisper-cli 完成正規化及轉錄；檢查狀態成功與 TXT／SRT／JSON 逐字稿存在。ffmpeg 的 `-version` 啟動檢查仍會執行。樣本只留在 `build-deps`，不進入安裝檔、zip 或 bundle。打包版 Windows 的內建工具查找由 `Meeting Desk Web.exe --self-test` 覆蓋。建置器固定安裝已核對的 Inno Setup 6.7.4，繁體中文語言檔於建置時下載並核對，不存入 repo。

Windows 版 whisper-cli 使用 ANSI 命令列，無法接收中文等非 ASCII 的 `--prompt` 文字；轉錄核心會以繁體中文錯誤明確拒絕。音檔、模型與輸出路徑則透過每次轉錄的 ASCII 暫存工作目錄處理。

安裝檔編譯後，CI 會以目前使用者身分靜默安裝，檢查安裝檔案、開始功能表捷徑與 HKCU 解除安裝項目，再執行已安裝程式的 `--self-test --expect-first-run`。此模式以有效本機權杖讀取 `/api/setup`，確認打包狀態與首次使用引導；讀取不會寫入設定檔或會議資料夾。CI 接著放入暫時假模型、靜默解除安裝，確認程式與捷徑移除且模型保留，最後清除假模型。每個程序都有逾時限制；失敗時會顯示安裝日誌最後 50 行。

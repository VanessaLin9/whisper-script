# Meeting Desk｜本機會議轉錄工作台

匯入音檔，在自己的電腦完成轉錄、訂正與會議整理。

## 下載

- [下載 Windows 安裝檔](https://github.com/VanessaLin9/whisper-script/releases/latest/download/MeetingDesk-Setup-win64.exe)
- [查看所有版本與 SHA-256](https://github.com/VanessaLin9/whisper-script/releases)

## 能做什麼

Meeting Desk 可匯入本機音檔，以 whisper.cpp 在本機轉錄，產生逐字稿與時間軸，再做預清洗與人工訂正。確認內容後，可交給 AI 助理清洗及整理會議記錄。選用的 MCP 工具也能讓 AI 助理開始轉錄、查詢進度與接續清洗。音檔與逐字稿都只存在你的電腦，不會因本機轉錄而上傳。

轉錄時會顯示完成百分比；有足夠資料時也會顯示估計剩餘時間。執行緒預設為邏輯核心數的一半，最多 8 個，可在「環境與設定」自行調整；欄位留空就是自動。

## 系統需求

Windows 10／11 64 位元。建議至少 8 GB 記憶體與 4 GB 可用硬碟空間；偵測到 NVIDIA 顯卡時建議 medium 模型，否則建議 small。首次開啟需要網路下載模型。Mac 目前請依[開發者說明](docs/development.md)安裝。

Windows 有 NVIDIA 顯卡時，可在「環境與設定」下載 GPU 加速套件。套件從 [whisper.cpp 官方 GitHub release](https://github.com/ggml-org/whisper.cpp)直接下載，Meeting Desk 不重新包裝或散布。套件含 NVIDIA CUDA runtime、cuBLAS、NVRTC 的 `cudart64_12.dll`、`cublas64_12.dll`、`cublasLt64_12.dll`、`nvrtc64_120_0.dll`、`nvrtc-builtins64_124.dll`，均屬 [NVIDIA CUDA Toolkit EULA](https://docs.nvidia.com/cuda/eula/index.html) Attachment A 可再散布元件。需要 NVIDIA 驅動 551.61 以上，不需安裝 CUDA Toolkit。未下載或 GPU 執行失敗時會用安裝檔內建的 CPU 版轉錄。

## 安裝與啟動

1. 從上方連結下載安裝檔並執行。第一版沒有程式碼簽章；若 SmartScreen 顯示「Windows 已保護您的電腦」，請先核對雜湊，再按「其他資訊」→「仍要執行」。
2. 安裝完成後，從開始功能表開啟 Meeting Desk。安裝位置是 `%LOCALAPPDATA%\Programs\Meeting Desk\`，不需要管理員權限。
3. 首次啟動精靈會下載多語言模型。medium 約 1.5 GB，small 約 488 MB。下載可續傳，完成後會核對大小與 SHA-256；下載完成前不能轉錄。模型位於 `%LOCALAPPDATA%\WhisperScript\whisper\models\`。

若不想安裝，可下載 `MeetingDesk-<版本>-win64.zip`，解壓完整資料夾後直接執行 `Meeting Desk Web.exe`；不要只取出 exe。若獨立視窗無法開啟，請安裝 Microsoft Edge WebView2 Runtime。

想核對下載檔，在 PowerShell 執行：

```powershell
Get-FileHash .\MeetingDesk-Setup-win64.exe -Algorithm SHA256
```

將結果與同一版本 Release 的 `SHA256SUMS.txt` 比對。安裝檔也隨附第三方授權與 FFmpeg 原始碼取得說明。

## 提示詞與 AI 助理

安裝版不附任何個人提示詞。在工作台的「提示詞」頁，可用通用範例開始、從舊電腦匯入、開啟資料夾自行新增 Markdown，也可匯出後搬到新電腦。建立範例後請依自己的需求改寫並重新整理清單。詳見[操作指南](docs/agent-guide.md)。

## 常見問題

**首次下載中斷怎麼辦？** 重新開啟後可續傳；校驗失敗時請重試並確認硬碟空間。

**可以在 Windows 直接錄音嗎？** 第一版請先用其他工具錄音，再將音檔匯入 Meeting Desk。

**資料會傳到雲端嗎？** 本機轉錄不會上傳音檔或逐字稿。若你選擇將內容交給外部 AI 助理，請自行確認所用服務的資料處理方式。

**如何移除模型？** 可在工作台管理模型，或在解除安裝開始前的詢問視窗選「是」，一併刪除已下載的模型及下載暫存檔。預設選「否」；靜默解除安裝也會保留模型。會議資料與設定一律保留；會議資料預設位於文件資料夾的 `MeetingRecords`。

## 開發者

CLI、Mac 原生 Desk、設定、MCP、測試與 Windows 建置詳見[開發者說明](docs/development.md)。

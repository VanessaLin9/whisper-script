# Meeting Desk｜本機會議轉錄工作台

匯入音檔，在自己的電腦完成轉錄、訂正與會議整理。

Mac 使用者可直接貼給 AI 助理：「請幫我安裝 Meeting Desk：https://github.com/VanessaLin9/whisper-script ，照 repo 的 docs/agent-guide.md〈Mac 安裝（由 agent 執行）〉做；需要我操作系統視窗時先告訴我。」詳見[Mac 安裝說明](docs/agent-guide.md#mac-安裝由-agent-執行)。

## 下載

- [下載 Windows 安裝檔](https://github.com/VanessaLin9/whisper-script/releases/latest/download/MeetingDesk-Setup-win64.exe)
- [查看所有版本與 SHA-256](https://github.com/VanessaLin9/whisper-script/releases)

## 能做什麼

Meeting Desk 可匯入本機音檔，以 whisper.cpp 在本機轉錄，產生逐字稿與時間軸，再做預清洗與人工訂正。確認內容後，可交給 AI 助理清洗及整理會議記錄。選用的 MCP 工具也能讓 AI 助理開始轉錄、查詢進度與接續清洗；助理先用 `environment` 判斷是否需要 GPU 設定。需要操作時，唯讀的 `open_settings` 才會打開「環境與設定」並標亮該按的地方；沒有 NVIDIA、套件已安裝或使用 Mac 時會跳過，不開視窗，並在 `message` 說明原因。下載與儲存設定仍由你操作。音檔與逐字稿都只存在你的電腦，不會因本機轉錄而上傳。

Windows 安裝版首次啟動時，可在「接上 AI 助理」一步複製本機 MCP 設定，或把指令貼給自己的助理代為設定；這一步可略過，不影響轉錄。之後可在「環境與設定 → 接上 AI 助理」重開並測試連線。Mac 沒有首次啟動精靈；左側按鈕是「接上 AI 助理」，齒輪旁是「本機設定」。詳細說明見[接上 AI 助理](docs/agent-guide.md#接上-ai-助理)。

新安裝的轉錄語言預設為 `auto` 自動偵測。Windows 在「環境與設定」的進階選項改選；Mac 在「本機設定」的「進階：轉錄語言」。畫面會顯示目前的設定（自動偵測、中文、英文、日文或韓文）。MCP `transcribe_start` 不帶 `language` 時沿用目前設定；有帶時只覆蓋這次轉錄。若中文為主的中英夾雜會議被誤判，請改選中文。

轉錄時會顯示完成百分比；有足夠資料時也會顯示估計剩餘時間。執行緒預設為邏輯核心數的一半，最多 8 個，可在「環境與設定」自行調整；欄位留空就是自動。

## 系統需求

Windows 10／11 64 位元。建議至少 8 GB 記憶體與 4 GB 可用硬碟空間；偵測到 NVIDIA 顯卡時建議 medium 模型，否則建議 small。首次開啟需要網路下載模型。Mac 可請 AI 助理依[Mac 安裝說明](docs/agent-guide.md#mac-安裝由-agent-執行)安裝。

## Mac

Mac 的 App 裝在專案資料夾的 `.local/Meeting Desk.app`，不在「應用程式」資料夾。`.local` 以點開頭，Finder 預設會隱藏。之後要打開，請助理執行 `open "<專案路徑>/.local/Meeting Desk.app"`，或在 Finder 按 Command+Shift+. 後雙擊該 App。也可以把 App 拖到 Dock，或請助理在桌面做替身。

Mac 沒有 Windows 的首次啟動精靈。左上角按「匯入音檔」，空白頁按「選擇音訊檔案」。左下是「本機設定」。還沒接上助理時，左側「接上 AI 助理」會比較醒目，畫面也有一句可關掉的提示；略過不影響轉錄。經由助理匯入的會議會自動出現在清單裡。安裝、重新打開與解除安裝的完整步驟見[Mac 安裝說明](docs/agent-guide.md#mac-安裝由-agent-執行)。

## 快速開始

Windows 安裝版：首次開啟先讓安裝精靈下載建議模型，並確認會議資料夾。之後按「一鍵轉錄」→「瀏覽檔案」（也可拖入音檔）→「開始轉錄」。

Windows 有 NVIDIA 顯卡但 GPU 套件未安裝、下載中或損毀時，助理會呼叫 `open_settings(section=gpu)`，再請你按畫面亮起來的地方；套件已安裝就直接開始轉錄，不用打開設定頁。沒有 NVIDIA 時直接選 small，Mac 選 medium 並自動使用 Metal，Linux 使用 CPU 轉錄，也不用打開 GPU 設定頁。套件從 [whisper.cpp 官方 GitHub release](https://github.com/ggml-org/whisper.cpp)直接下載，Meeting Desk 不重新包裝或散布。套件含 NVIDIA CUDA runtime、cuBLAS、NVRTC 的 `cudart64_12.dll`、`cublas64_12.dll`、`cublasLt64_12.dll`、`nvrtc64_120_0.dll`、`nvrtc-builtins64_124.dll`，均屬 [NVIDIA CUDA Toolkit EULA](https://docs.nvidia.com/cuda/eula/index.html) Attachment A 可再散布元件。需要 NVIDIA 驅動 551.61 以上，不需安裝 CUDA Toolkit。未下載或 GPU 執行失敗時會用安裝檔內建的 CPU 版轉錄。

完成後畫面直接顯示 TXT 與 SRT 路徑，可按「打開資料夾」；重新整理頁面後選取該會議仍會顯示既有路徑。貼上絕對路徑收在進階選項。打包視窗使用系統原生選檔；純瀏覽器選檔或拖放時，檔案只會送到本機 `127.0.0.1` 的暫存檔，匯入會議資料夾後即刪除暫存檔。錄音時間會先依原檔名及音訊 metadata 推定，再參考檔案修改時間；請在匯入前確認。

模型、轉錄後端與執行緒沿用目前設定；首次預設依硬體推薦：NVIDIA 用 medium，其他 Windows 用 small，Mac 用 medium／Metal。曾手動儲存的設定不會被推薦值覆蓋。NVIDIA 套件尚未安裝時，沿用既有的一次詢問與 CPU 退回。模型未下載時，打包版的設定精靈會先下載驗證。

## 轉錄設定怎麼選

| 電腦現況 | 直接照做 |
| --- | --- |
| Windows 偵測到 NVIDIA，套件未安裝、下載中或損毀 | 由助理開啟設定頁處理套件，模型選 medium；若不想下載套件，選 small。 |
| Windows 偵測到 NVIDIA，套件已安裝 | 直接開始轉錄，建議 medium，不用開設定頁。 |
| Windows 沒偵測到 NVIDIA | 模型選 small。medium 仍可選，但沒有顯卡加速，轉錄會明顯變慢；只有很在意準確度且願意等待時才選。 |
| Mac | 模型選 medium；whisper-cli 會自動使用 Metal（Apple GPU），不需要 CUDA 套件。 |
| Linux | 使用 CPU 轉錄，建議 medium；不需要 CUDA 套件。 |

轉錄方式建議保留「自動使用 GPU」：Windows 有 NVIDIA 且套件已安裝就用 GPU，其餘情況用 CPU。「改用 CPU」即使套件已安裝也會強制用 CPU，僅在 GPU 不穩或要對照速度時使用。執行緒建議留空，自動使用邏輯核心數的一半、最多 8 個。small 約 488 MB、較快；medium 約 1.5 GB、中文較準，約需兩倍時間。一般會議依上表選即可。

GPU 套件來自 whisper.cpp 官方 release，下載約 736 MB、解壓後約 1.3 GB，下載前約需 2.1 GB 可用空間。套件位於 `%LOCALAPPDATA%\WhisperScript\accelerators\cuda\b5907\`，可在「環境與設定」下載或移除；轉錄中或下載中不能移除。下載可續傳，完成會核對 SHA-256，不需另外安裝 CUDA Toolkit。

第一次使用 GPU 時，開始約需 1 分鐘準備；畫面會顯示「準備中」，等進度較穩定後才顯示剩餘時間。下載套件中途取消時，已下載的部分會保留，可按「下載套件」續傳。

在既有會議按「用目前模型重新轉錄」，Meeting Desk 會先把舊逐字稿、時間軸、預清洗稿、訂正稿及清洗稿備份到該會議的「轉錄前備份」，再重新產生逐字稿；新稿要重新清洗及確認。按「刪除會議」會刪掉該會議資料夾及其中的音檔副本、稿件、備份與筆記，操作前會再次確認。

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

安裝版不附任何個人提示詞，但內建「不用提示詞／只順一次」校字選項。會議記錄另選格式，預設由 agent 依內容整理；背景提示詞可留空，只有專有名詞或團隊習慣等額外背景才需要選用。轉錄完成後可直接按「清洗」交給 AI 助理；不清洗、直接使用 TXT／SRT 也可以。在工作台的「提示詞」頁，可用通用範例開始、從舊電腦匯入、開啟資料夾自行新增 Markdown，也可匯出後搬到新電腦。建立範例後請依自己的需求改寫並重新整理清單。詳見[操作指南](docs/agent-guide.md)。

## 常見問題

**空間不足或下載中斷怎麼辦？** 模型和 GPU 套件下載前都會先檢查空間；先清出空間再重試。下載中斷後重新開啟可續傳。

**SHA-256 驗證失敗或檔案不完整怎麼辦？** 在「環境與設定」移除損毀套件後重新下載；模型則在工作台刪除後重新下載。

**GPU 失敗後怎麼辦？** 若顯示「GPU 失敗，已改用 CPU 完成」，這次結果仍可用，不必重跑。之後可更新 NVIDIA 驅動至 551.61 以上，或暫時在「環境與設定」改用 CPU，不必重裝程式。

**出現「轉錄警告」怎麼辦？** 同一句重複太多次時，後段可能沒有轉出來；請檢查結果，必要時換模型或再轉一次。會議不會被標成失敗。

**會議資料夾在 OneDrive 同步的「文件」裡怎麼辦？** OneDrive 可能在清理暫存時鎖住檔案，使畫面顯示失敗，即使逐字稿已產生。請把會議資料根目錄改到非 OneDrive 路徑。

**SmartScreen 阻擋安裝怎麼辦？** 先核對 Release 的 SHA-256，再按「其他資訊」→「仍要執行」。其他錯誤訊息會用白話說明，照畫面上的下一步做。

**可以在 Windows 直接錄音嗎？** 第一版請先用其他工具錄音，再將音檔匯入 Meeting Desk。

**資料會傳到雲端嗎？** 本機轉錄不會上傳音檔或逐字稿。若你選擇將內容交給外部 AI 助理，請自行確認所用服務的資料處理方式。

**如何移除模型？** 可在工作台管理模型，或在解除安裝開始前的詢問視窗選「是」，一併刪除已下載的模型及下載暫存檔。預設選「否」；靜默解除安裝也會保留模型。會議資料與設定一律保留；會議資料預設位於文件資料夾的 `MeetingRecords`。

## 開發者

CLI、Mac 原生 Desk、設定、MCP、測試與 Windows 建置詳見[開發者說明](docs/development.md)。

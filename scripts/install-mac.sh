#!/usr/bin/env bash
# Meeting Desk macOS installer. Keep user settings and meeting data untouched.
set -uo pipefail
export PYTHONDONTWRITEBYTECODE=1

SOURCE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$SOURCE_REPO"
WHISPER_ROOT="${WHISPER_ROOT:-$HOME/whisper.cpp}"
MODEL_DIR=""
MODEL=medium
DRY_RUN=0
NO_OPEN=0
SKIP_MODEL=0
STEP=0
TOTAL=9

finish() {
  local status="$1" code="$2" reason="$3"
  if [[ "$status" == ok ]]; then
    echo "總結：Meeting Desk 安裝完成。${reason}"
  else
    echo "總結：${reason}"
  fi
  echo "RESULT: $status${reason:+ - $reason}"
  exit "$code"
}
fail() { echo "失敗：$1 下一步：修正後重新執行本腳本。"; finish failed 1 "$1"; }
needs_user() { echo "請先完成系統操作：$1 完成後重新執行本腳本。"; finish needs_user 10 "$1"; }
step() { STEP=$((STEP + 1)); echo "[步驟 $STEP/$TOTAL] 正在$1…"; }
done_step() { echo "完成：$1"; }
skip_step() { echo "略過（已安裝）：$1"; }
plan_step() { echo "檢查模式：將$1"; }
usage() {
  echo "用法：bash scripts/install-mac.sh [--repo 路徑] [--whisper-root 路徑] [--model-dir 路徑] [--model small|medium] [--skip-model] [--dry-run] [--no-open]"
}

while (($#)); do
  case "$1" in
    --repo|--whisper-root|--model-dir|--model)
      (($# >= 2)) || { usage; finish failed 2 "參數 $1 缺少值。"; }
      case "$1" in
        --repo) REPO="$2" ;; --whisper-root) WHISPER_ROOT="$2" ;;
        --model-dir) MODEL_DIR="$2" ;; --model) MODEL="$2" ;;
      esac
      shift 2 ;;
    --skip-model) SKIP_MODEL=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-open) NO_OPEN=1; shift ;;
    --help|-h) usage; exit 0 ;;
    *) usage; finish failed 2 "不認得參數 $1。" ;;
  esac
done
[[ "$MODEL" == medium || "$MODEL" == small ]] || finish failed 2 "模型只支援 medium 或 small。"
[[ "$REPO" == /* && "$WHISPER_ROOT" == /* ]] || finish failed 2 "安裝位置必須是絕對路徑。"
[[ -z "$MODEL_DIR" || "$MODEL_DIR" == /* ]] || finish failed 2 "模型目錄必須是絕對路徑。"
[[ -f "$REPO/scripts/build-desktop.sh" && -f "$REPO/packaging/dependencies.json" ]] || finish failed 2 "找不到完整的 Meeting Desk repo。"
[[ -n "$MODEL_DIR" ]] || MODEL_DIR="$WHISPER_ROOT/models"
if [[ "$(uname -s)" != Darwin ]]; then
  finish failed 1 "此腳本只適用 macOS；Windows 請使用 README 的安裝檔。"
fi

step "檢查 Xcode 命令列工具"
if xcode-select -p >/dev/null 2>&1 && command -v xcrun >/dev/null 2>&1; then
  skip_step "Xcode 命令列工具"
elif ((DRY_RUN)); then
  plan_step "開啟 Xcode 命令列工具安裝視窗"
else
  xcode-select --install >/dev/null 2>&1 || true
  needs_user "請在跳出的 Xcode 命令列工具視窗按「安裝」並等候完成。"
fi

step "檢查 Python 3.10 以上版本"
PYTHON=""
for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; then
    PYTHON="$(command -v "$candidate")"
    break
  fi
done
if [[ -n "$PYTHON" ]]; then skip_step "Python 3.10+ ($PYTHON)"; else plan_step "安裝 Python 3.12"; fi

step "檢查 FFmpeg 與 CMake"
PACKAGES=()
command -v ffmpeg >/dev/null 2>&1 || PACKAGES+=(ffmpeg)
command -v cmake >/dev/null 2>&1 || PACKAGES+=(cmake)
[[ -n "$PYTHON" ]] || PACKAGES+=(python@3.12)
if ((${#PACKAGES[@]} == 0)); then
  skip_step "FFmpeg 與 CMake"
else
  if ! command -v brew >/dev/null 2>&1; then
    for prefix in /opt/homebrew/bin /usr/local/bin; do
      if [[ -x "$prefix/brew" ]]; then PATH="$prefix:$PATH"; break; fi
    done
  fi
  if ! command -v brew >/dev/null 2>&1; then
    if ((DRY_RUN)); then plan_step "從 Homebrew 官方網站安裝 Homebrew，再安裝 ${PACKAGES[*]}"; else
      needs_user "請到 https://brew.sh 依官方說明安裝 Homebrew；若出現電腦密碼提示，請自行在系統視窗輸入。"
    fi
  elif ((DRY_RUN)); then
    plan_step "透過 Homebrew 安裝 ${PACKAGES[*]}"
  else
    HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install "${PACKAGES[@]}" || fail "Homebrew 安裝失敗；請查看上方訊息。"
    [[ -n "$PYTHON" ]] || PYTHON="$(brew --prefix python@3.12)/bin/python3.12"
    done_step "${PACKAGES[*]}"
  fi
fi

step "檢查 whisper.cpp 原始碼"
if [[ -f "$WHISPER_ROOT/CMakeLists.txt" ]]; then
  skip_step "whisper.cpp 原始碼"
elif [[ -e "$WHISPER_ROOT" ]]; then
  fail "whisper.cpp 目錄已存在但不完整，請人工檢查 $WHISPER_ROOT。"
elif ((DRY_RUN)); then
  plan_step "從 ggml-org/whisper.cpp 官方 GitHub 複製原始碼"
else
  command -v git >/dev/null 2>&1 || fail "找不到 git，請先完成 Xcode 命令列工具安裝。"
  git clone https://github.com/ggml-org/whisper.cpp "$WHISPER_ROOT" || fail "無法複製 whisper.cpp；請檢查網路。"
  done_step "whisper.cpp 原始碼"
fi

step "檢查 whisper-cli 與 Metal 編譯"
CLI="$WHISPER_ROOT/build/bin/whisper-cli"
if [[ -x "$CLI" ]] && ! { [[ -f "$WHISPER_ROOT/build/CMakeCache.txt" ]] && grep -q '^GGML_METAL:BOOL=OFF$' "$WHISPER_ROOT/build/CMakeCache.txt"; }; then
  skip_step "whisper-cli"
elif ((DRY_RUN)); then
  plan_step "以 Metal 編譯 whisper-cli"
else
  cmake -S "$WHISPER_ROOT" -B "$WHISPER_ROOT/build" -DGGML_METAL=ON -DCMAKE_BUILD_TYPE=Release || fail "CMake 設定失敗。"
  cmake --build "$WHISPER_ROOT/build" --config Release -j 4 || fail "whisper-cli 編譯失敗。"
  [[ -x "$CLI" ]] || fail "編譯完成後仍找不到 whisper-cli。"
  done_step "whisper-cli（Metal）"
fi

step "檢查並驗證 $MODEL 模型"
if ((SKIP_MODEL)); then
  echo "略過（依參數指定）：模型；首次轉錄前仍須下載。"
elif ((DRY_RUN)); then
  if [[ -n "$PYTHON" ]]; then
    (cd "$REPO" && "$PYTHON" -m src.mac_install_model --model "$MODEL" --folder "$MODEL_DIR" --dry-run) || fail "模型檢查失敗。"
  else
    plan_step "從 Hugging Face 官方來源下載並驗證模型"
  fi
else
  (cd "$REPO" && "$PYTHON" -m src.mac_install_model --model "$MODEL" --folder "$MODEL_DIR") || fail "模型驗證或下載失敗。"
  if [[ "$MODEL_DIR" != "$WHISPER_ROOT/models" ]]; then
    MODEL_LINK="$WHISPER_ROOT/models/ggml-$MODEL.bin"
    if [[ ( -e "$MODEL_LINK" || -L "$MODEL_LINK" ) && ! "$MODEL_LINK" -ef "$MODEL_DIR/ggml-$MODEL.bin" ]]; then
      fail "whisper.cpp 預設模型位置已有另一個檔案，請檢查 $MODEL_LINK。"
    fi
    if [[ ! -e "$MODEL_LINK" ]]; then
      mkdir -p "$WHISPER_ROOT/models" || fail "無法建立模型目錄。"
      ln -s "$MODEL_DIR/ggml-$MODEL.bin" "$MODEL_LINK" || fail "無法讓 Meeting Desk 使用自訂模型目錄。"
    fi
  fi
fi

step "檢查 Python 虛擬環境與 MCP 套件"
VENV="$REPO/.venv/bin/python"
if [[ -x "$VENV" ]] && "$VENV" -c 'from src.mcp_server.server import create_server; create_server()' >/dev/null 2>&1; then
  skip_step "Python 虛擬環境與 MCP 套件"
elif ((DRY_RUN)); then
  plan_step "建立 .venv 並安裝 requirements-mcp.txt"
else
  [[ -x "$VENV" ]] || "$PYTHON" -m venv "$REPO/.venv" || fail "建立 .venv 失敗。"
  "$VENV" -m pip install -r "$REPO/requirements-mcp.txt" || fail "MCP 套件安裝失敗；請檢查網路。"
  done_step "Python 虛擬環境與 MCP 套件"
fi

step "檢查 Meeting Desk 設定與原生 App"
APP="$REPO/.local/Meeting Desk.app"
APP_BIN="$APP/Contents/MacOS/MeetingDesk"
if ((DRY_RUN)); then
  [[ -x "$APP_BIN" ]] && skip_step "原生 App" || plan_step "編譯原生 App"
else
  # Existing values are preserved; only absent install-related keys are added.
  if [[ "$WHISPER_ROOT" != "$HOME/whisper.cpp" || "$MODEL" != medium ]]; then
    mkdir -p "$REPO/.local" || fail "無法建立本機設定目錄。"
    (cd "$REPO" && "$VENV" - "$WHISPER_ROOT" "$MODEL" <<'PY'
import json, pathlib, sys
path = pathlib.Path('.local/desktop_settings.json')
saved = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
if not isinstance(saved, dict):
    raise ValueError('設定檔格式不正確')
updated = dict(saved)
updated.setdefault('whisper_root', sys.argv[1])
updated.setdefault('model', sys.argv[2])
if updated != saved or not path.exists():
    with path.open('w', encoding='utf-8') as stream:
        json.dump(updated, stream, ensure_ascii=False)
PY
    ) || fail "無法建立本機設定；既有設定不會被覆寫。"
  fi
  if [[ -x "$APP_BIN" && "$APP_BIN" -nt "$REPO/desktop/MeetingDesk.swift" && "$APP_BIN" -nt "$REPO/desktop/MeetingNotesMarkdown.swift" && "$APP_BIN" -nt "$REPO/scripts/build-desktop.sh" ]]; then
    skip_step "原生 App"
  else
    MEETING_PYTHON="$VENV" bash "$REPO/scripts/build-desktop.sh" || fail "原生 App 編譯失敗；請檢查 Xcode 命令列工具。"
    done_step "原生 App"
  fi
fi

step "開啟 App 並檢查 AI 助理連線"
if ((DRY_RUN)); then
  plan_step "開啟 App 並取得 MCP 連線設定（不會更動 agent 設定）"
  finish ok 0 "這是檢查模式，沒有變更檔案。"
fi
if ((NO_OPEN)); then echo "略過（依參數指定）：不開啟 App。"; else
  open "$APP" || fail "無法開啟 Meeting Desk App。"
  done_step "已開啟 Meeting Desk"
fi
CONNECTION="$(cd "$REPO" && printf '%s\n' '{"action":"agent_connection"}' | "$VENV" -m src.desktop)" || fail "無法取得 AI 助理連線資訊。"
printf '%s\n' "$CONNECTION" | "$VENV" -c '
import json, sys
lines = [json.loads(line) for line in sys.stdin if line.strip()]
result = next((line for line in reversed(lines) if line.get("type") == "result"), {})
if not result.get("ok"):
    print("AI 助理連線檢查失敗：" + str(result.get("error", "未知原因")))
    sys.exit(1)
info = result.get("data", result)
print("AI 助理連線：" + info.get("status", "未知"))
if info.get("server_ok"):
    print("給 AI 助理的指示：" + info.get("instruction", ""))
else:
    print("下一步：" + info.get("hint", "請檢查 MCP 套件。"))
    print("安裝指令：" + info.get("install_command", ""))
' || fail "AI 助理連線資訊解析失敗。"
if ((SKIP_MODEL)); then
  finish ok 0 "已依參數略過模型；首次轉錄前須下載。請讓 AI 助理加入上方 MCP 設定，重新載入後呼叫 meeting-desk 的 environment 驗證。"
fi
finish ok 0 "請讓 AI 助理加入上方 MCP 設定，重新載入後呼叫 meeting-desk 的 environment 驗證。"

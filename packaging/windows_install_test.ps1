$ErrorActionPreference = 'Stop'

$setup = Join-Path (Resolve-Path 'release').Path "MeetingDesk-Setup-$env:APP_VERSION.exe"
$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Meeting Desk'
$shortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Meeting Desk.lnk'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetingDesk.VanessaLin9_is1'
$model = Join-Path $env:LOCALAPPDATA 'WhisperScript\whisper\models\ggml-tiny.bin'
$installLog = Join-Path $env:RUNNER_TEMP 'meeting-desk-install.log'
$testRoot = Join-Path $env:RUNNER_TEMP 'meeting-desk-first-run-test'
$createdModel = $false

function Assert-True($condition, $message) {
    if (-not $condition) { throw $message }
}

function Invoke-BoundedProcess($file, $arguments, $seconds) {
    # ArgumentList 逐項傳遞含空白的路徑；GUI 程序也有可檢查的結束碼。
    $info = [System.Diagnostics.ProcessStartInfo]::new($file)
    $info.UseShellExecute = $false
    foreach ($argument in $arguments) { [void]$info.ArgumentList.Add($argument) }
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw '無法啟動程序' }
        if (-not $process.WaitForExit($seconds * 1000)) {
            $process.Kill($true)
            $process.WaitForExit()
            throw '程序執行逾時'
        }
        if ($process.ExitCode -ne 0) { throw "程序結束碼不為 0：$($process.ExitCode)" }
    } finally {
        $process.Dispose()
    }
}

try {
    Assert-True (Test-Path $setup) '找不到安裝檔'
    Assert-True (-not (Test-Path $installDir)) '測試前安裝目錄已存在'
    Assert-True (-not (Test-Path $uninstallKey)) '測試前 Uninstall 項目已存在'
    Assert-True (-not (Test-Path $model)) '測試前假模型檔已存在'

    Invoke-BoundedProcess $setup @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$installLog") 180
    foreach ($relative in @('Meeting Desk Web.exe', 'whisper\build\bin\whisper-cli.exe',
                            'bin\ffmpeg.exe', 'THIRD_PARTY_LICENSES.txt', 'FFmpeg-LICENSE.txt', 'unins000.exe')) {
        Assert-True (Test-Path (Join-Path $installDir $relative) -PathType Leaf) "安裝內容缺少：$relative"
    }
    Assert-True (Test-Path $shortcut -PathType Leaf) '開始功能表捷徑不存在'
    Assert-True (Test-Path $uninstallKey) 'HKCU Uninstall 項目不存在'
    Assert-True ((Get-ItemProperty $uninstallKey).DisplayName -eq 'Meeting Desk') 'Uninstall 項目名稱不符'
    Assert-True (-not (Test-Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetingDesk.VanessaLin9_is1')) '不得註冊到 HKLM'

    Assert-True (-not (Test-Path $testRoot)) '首次啟動測試目錄已存在'
    New-Item -ItemType Directory -Path $testRoot | Out-Null
    $env:WHISPER_SCRIPT_CONFIG_DIR = Join-Path $testRoot 'config'
    $env:WHISPER_SCRIPT_DATA_DIR = Join-Path $testRoot 'data'
    $env:MEETING_RECORDS_DIR = Join-Path $testRoot 'meetings'
    Invoke-BoundedProcess (Join-Path $installDir 'Meeting Desk Web.exe') @('--self-test', '--expect-first-run') 60

    New-Item -ItemType Directory -Force -Path (Split-Path $model) | Out-Null
    [System.IO.File]::WriteAllBytes($model, [byte[]](1, 2, 3))
    $createdModel = $true
    Invoke-BoundedProcess (Join-Path $installDir 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') 120
    $deadline = (Get-Date).AddSeconds(120)
    while (((Test-Path $uninstallKey) -or @(Get-ChildItem $installDir -Force -ErrorAction SilentlyContinue).Count -gt 0) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
    }
    Assert-True (@(Get-ChildItem $installDir -Force -ErrorAction SilentlyContinue).Count -eq 0) '安裝目錄未清除'
    Assert-True (-not (Test-Path $shortcut)) '開始功能表捷徑未移除'
    Assert-True (-not (Test-Path $uninstallKey)) 'HKCU Uninstall 項目未移除'
    Assert-True (Test-Path $model -PathType Leaf) '靜默解除安裝刪除了模型'
} catch {
    Write-Error $_.Exception.Message -ErrorAction Continue
    if (Test-Path $installLog) {
        Write-Host 'install.log 最後 50 行：'
        Get-Content $installLog -Tail 50
    }
    exit 1
} finally {
    if ($createdModel) { Remove-Item $model -Force -ErrorAction SilentlyContinue }
    if (Test-Path $testRoot) { Remove-Item $testRoot -Recurse -Force -ErrorAction SilentlyContinue }
}

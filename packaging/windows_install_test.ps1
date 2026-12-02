$ErrorActionPreference = 'Stop'

$setup = Join-Path (Resolve-Path 'release').Path "MeetingDesk-Setup-$env:APP_VERSION.exe"
$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Meeting Desk'
$shortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Meeting Desk.lnk'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetingDesk.VanessaLin9_is1'
$model = Join-Path $env:LOCALAPPDATA 'WhisperScript\whisper\models\ggml-tiny.bin'
$installLog = Join-Path $env:RUNNER_TEMP 'meeting-desk-install.log'
$createdModel = $false

function Assert-True($condition, $message) {
    if (-not $condition) { throw $message }
}

function Invoke-BoundedProcess($file, $arguments, $seconds) {
    # Start-Process -Wait 會等待衍生程序；工作逾時時由外層停止。
    $job = Start-Job -ScriptBlock {
        param($path, $argsList)
        $process = Start-Process -FilePath $path -ArgumentList $argsList -Wait -PassThru
        return $process.ExitCode
    } -ArgumentList $file, ($arguments -join ' ')
    try {
        $done = Wait-Job -Job $job -Timeout $seconds
        if (-not $done) {
            Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $file } |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
            throw '程序執行逾時'
        }
        $code = Receive-Job -Job $job -ErrorAction Stop
        if ($job.State -ne 'Completed' -or $code -ne 0) { throw "程序結束碼不為 0：$code" }
    } finally {
        if ($job.State -eq 'Running') { Stop-Job -Job $job }
        Remove-Job -Job $job -Force
    }
}

try {
    Assert-True (Test-Path $setup) '找不到安裝檔'
    Assert-True (-not (Test-Path $installDir)) '測試前安裝目錄已存在'
    Assert-True (-not (Test-Path $uninstallKey)) '測試前 Uninstall 項目已存在'
    Assert-True (-not (Test-Path $model)) '測試前假模型檔已存在'

    Invoke-BoundedProcess $setup @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', "/LOG=`"$installLog`"") 180
    foreach ($relative in @('Meeting Desk Web.exe', 'whisper\build\bin\whisper-cli.exe',
                            'bin\ffmpeg.exe', 'THIRD_PARTY_LICENSES.txt', 'FFmpeg-LICENSE.txt', 'unins000.exe')) {
        Assert-True (Test-Path (Join-Path $installDir $relative) -PathType Leaf) "安裝內容缺少：$relative"
    }
    Assert-True (Test-Path $shortcut -PathType Leaf) '開始功能表捷徑不存在'
    Assert-True (Test-Path $uninstallKey) 'HKCU Uninstall 項目不存在'
    Assert-True ((Get-ItemProperty $uninstallKey).DisplayName -eq 'Meeting Desk') 'Uninstall 項目名稱不符'
    Assert-True (-not (Test-Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetingDesk.VanessaLin9_is1')) '不得註冊到 HKLM'

    Invoke-BoundedProcess (Join-Path $installDir 'Meeting Desk Web.exe') @('--self-test', '--expect-first-run') 60

    New-Item -ItemType Directory -Force -Path (Split-Path $model) | Out-Null
    [System.IO.File]::WriteAllBytes($model, [byte[]](1, 2, 3))
    $createdModel = $true
    Invoke-BoundedProcess (Join-Path $installDir 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') 120
    $deadline = (Get-Date).AddSeconds(120)
    while (((Test-Path $uninstallKey) -or ((Test-Path $installDir) -and @(Get-ChildItem $installDir -Force).Count -gt 0)) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
    }
    Assert-True (-not (Test-Path $installDir) -or @(Get-ChildItem $installDir -Force).Count -eq 0) '安裝目錄未清除'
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
}

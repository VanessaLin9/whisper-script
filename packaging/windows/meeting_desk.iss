#define AppVersion GetEnv("APP_VERSION")
#define NumericVersion GetEnv("NUMERIC_VERSION")
#define BundleDir GetEnv("BUNDLE_DIR")
#define OutputDir GetEnv("OUTPUT_DIR")
#define TraditionalChineseIsl GetEnv("TRADITIONAL_CHINESE_ISL")
[Setup]
AppId=MeetingDesk.VanessaLin9
AppName=Meeting Desk
AppVersion={#AppVersion}
UninstallDisplayName=Meeting Desk
VersionInfoVersion={#NumericVersion}
DefaultDirName={localappdata}\Programs\Meeting Desk
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DefaultGroupName=Meeting Desk
OutputDir={#OutputDir}
OutputBaseFilename=MeetingDesk-Setup-{#AppVersion}
SetupIconFile={#BundleDir}\MeetingDesk.ico
UninstallDisplayIcon={app}\MeetingDesk.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "chinesetraditional"; MessagesFile: "{#TraditionalChineseIsl}"

[CustomMessages]
chinesetraditional.DesktopShortcut=建立桌面捷徑
chinesetraditional.DeleteModels=是否一併刪除已下載的模型？
chinesetraditional.WebViewFailed=WebView2 安裝失敗。Meeting Desk 仍已安裝；請手動安裝 Microsoft Edge WebView2 Runtime，或使用瀏覽器模式。

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopShortcut}"; Flags: unchecked

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Meeting Desk"; Filename: "{app}\Meeting Desk Web.exe"; IconFilename: "{app}\MeetingDesk.ico"
Name: "{autodesktop}\Meeting Desk"; Filename: "{app}\Meeting Desk Web.exe"; IconFilename: "{app}\MeetingDesk.ico"; Tasks: desktopicon

[Code]
var
  DeleteModels: Boolean;

function HasWebView2: Boolean;
var
  V: string;
begin
  Result := (RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V) and (V <> '')) or
    (RegQueryStringValue(HKLM, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V) and (V <> '')) or
    (RegQueryStringValue(HKLM32, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V) and (V <> '')) or
    (RegQueryStringValue(HKLM64, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V) and (V <> ''));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if (CurStep = ssPostInstall) and not HasWebView2 then begin
    if not Exec(ExpandConstant('{app}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      MsgBox(ExpandConstant('{cm:WebViewFailed}'), mbInformation, MB_OK);
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  DeleteModels := False;
  if not UninstallSilent then
    DeleteModels := MsgBox(ExpandConstant('{cm:DeleteModels}'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
end;

procedure DeleteMatchingModels(const Folder, Pattern: string);
var
  FindRec: TFindRec;
begin
  if FindFirst(Folder + '\' + Pattern, FindRec) then begin
    try
      repeat
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0 then
          DeleteFile(Folder + '\' + FindRec.Name);
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Folder: string;
begin
  if (CurUninstallStep = usPostUninstall) and DeleteModels then begin
    Folder := ExpandConstant('{localappdata}\WhisperScript\whisper\models');
    DeleteMatchingModels(Folder, 'ggml-*.bin');
    DeleteMatchingModels(Folder, 'ggml-*.bin.verified.json');
    DeleteMatchingModels(Folder, 'ggml-*.bin.verified.json.tmp');
    DeleteMatchingModels(Folder, 'ggml-*.bin.part');
  end;
end;

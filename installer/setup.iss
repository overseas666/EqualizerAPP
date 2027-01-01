; Установщик EqualizerAPP. Собирается через build.py.
; TestRoot: сборка для проверки, без прав администратора и только в указанной папке.
#define App "EqualizerAPP"
#define ApoSite "https://sourceforge.net/projects/equalizerapo/files/latest/download"
#define LoudUrl "https://www.dropbox.com/scl/fi/32w2qx7qtr8d14bzzrnwr/LoudMax_v1_47_WIN_VST2.zip?rlkey=8nnbs9speatvm40fy9iax69kb&dl=1"
#define LoudSha "11cec4559de5194260432d11949a9e32fc8bbe0b94227d9b555bbda04641910a"
#define VcUrl "https://download.visualstudio.microsoft.com/download/pr/ced55bd0-7b56-4221-832d-ba87f2f40e8c/CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/VC_redist.x64.exe"
#define VcSha "cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b"
#define WebUrl "https://go.microsoft.com/fwlink/p/?LinkId=2124703"

[Setup]
#ifdef TestRoot
AppId=EqualizerAPP-test
PrivilegesRequired=lowest
DefaultDirName={#TestRoot}\app
OutputBaseFilename=EqualizerAPP-Setup-test
  #define Extra '--port 8331 --no-window --config-dir ' + TestRoot + '\conf --data ' + TestRoot + '\data'
#else
AppId={{7B0C5B52-3C0B-4B51-9C0E-2F6B8C0F4E19}
PrivilegesRequired=admin
DefaultDirName={autopf}\{#App}
OutputBaseFilename=EqualizerAPP-Setup
  #define Extra ""
#endif
AppName={#App}
AppVersion={#Version}
AppPublisher=overseas666
AppPublisherURL=https://github.com/overseas666/EqualizerAPP
VersionInfoVersion={#Version}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableWelcomePage=no
WizardStyle=modern
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#App}.exe
Compression=lzma2/max
SolidCompression=yes
ArchiveExtraction=full
CloseApplications=force
RestartApplications=no
OutputDir={#Out}

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Dist}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "notices.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "GPL-3.0.txt"; DestDir: "{app}"; Flags: ignoreversion
; плагины, которые уже стоят, не трогаем: на них могут держаться чужие настройки
Source: "{#Plugin}"; DestDir: "{code:Plugins}"; Flags: onlyifdoesntexist uninsrestartdelete; Check: HasApo
Source: "{#Voice}"; DestDir: "{code:Plugins}"; Flags: onlyifdoesntexist uninsrestartdelete; Check: HasApo
Source: "{tmp}\loudmax\LoudMax64.dll"; DestDir: "{code:Plugins}"; Flags: external skipifsourcedoesntexist onlyifdoesntexist uninsrestartdelete; Check: HasApo

[Icons]
Name: "{autoprograms}\{#App}"; Filename: "{app}\{#App}.exe"
#ifndef TestRoot
Name: "{autodesktop}\{#App}"; Filename: "{app}\{#App}.exe"
#endif

[Run]
Filename: "{app}\{#App}.exe"; Description: "Запустить {#App}"; Flags: postinstall nowait skipifsilent runasoriginaluser
Filename: "{app}\{#App}.exe"; Parameters: "{#Extra}"; Flags: nowait runasoriginaluser; Check: IsUpdate

[UninstallRun]
Filename: "{app}\{#App}.exe"; Parameters: "--uninstall {#Extra}"; Flags: runhidden waituntilterminated; RunOnceId: "apo"

[Code]
var
  ApoPage: TWizardPage;
  Loader: TDownloadWizardPage;
  ApoWasMissing: Boolean;

function ApoDir: String;
begin
#ifdef TestRoot
  Result := '{#TestRoot}\apo';
#else
  if not RegQueryStringValue(HKLM64, 'SOFTWARE\EqualizerAPO', 'InstallPath', Result) then Result := '';
#endif
  if (Result <> '') and not DirExists(Result) then Result := '';
end;

function HasApo: Boolean;
begin
  Result := ApoDir <> '';
end;

function Plugins(Param: String): String;
begin
  Result := ApoDir + '\VSTPlugins';
end;

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

procedure OpenSite(Sender: TObject);
var
  Code: Integer;
begin
  ShellExecAsOriginalUser('open', '{#ApoSite}', '', '', SW_SHOWNORMAL, ewNoWait, Code);
end;

procedure InitializeWizard;
var
  Text: TNewStaticText;
  Button: TNewButton;
begin
  ApoWasMissing := not HasApo;
  ApoPage := CreateCustomPage(wpWelcome, 'Сначала нужен EqualizerAPO', 'Бесплатная программа, через которую звук микрофона меняется в Discord и Zoom.');
  Text := TNewStaticText.Create(ApoPage);
  Text.Parent := ApoPage.Surface;
  Text.AutoSize := False;
  Text.WordWrap := True;
  Text.Width := ApoPage.SurfaceWidth;
  Text.Height := ScaleY(150);
  Text.Caption := '1. Нажми кнопку ниже: браузер скачает установщик EqualizerAPO. Запусти его.' + #13#10#13#10 +
    '2. В конце он покажет список устройств. Открой вкладку Capture devices (устройства записи) и отметь галочкой свой микрофон. Без этого ничего работать не будет.' + #13#10#13#10 +
    '3. Если он предложит перезагрузку, пока откажись.' + #13#10#13#10 +
    '4. Вернись сюда и нажми «Далее».';
  Button := TNewButton.Create(ApoPage);
  Button.Parent := ApoPage.Surface;
  Button.Top := Text.Height + ScaleY(12);
  Button.Width := ScaleX(210);
  Button.Height := ScaleY(30);
  Button.Caption := 'Скачать EqualizerAPO';
  Button.OnClick := @OpenSite;
  Loader := CreateDownloadPage('Загрузка компонентов', 'Скачиваю то, чего не хватает на этом компьютере.', nil);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = ApoPage.ID) and (WizardSilent or HasApo);
end;

function NeedVc: Boolean;
var
  Minor: Cardinal;
begin
  Result := not (RegQueryDWordValue(HKLM64, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Minor', Minor) and (Minor >= 40));
end;

{ Скачивание не обязано получиться: без LoudMax программа работает, только без выравнивания речи. }
function Fetch(Url, Name, Sha: String): Boolean;
begin
  Loader.Clear;
  Loader.Add(Url, Name, Sha);
  Loader.Show;
  try
    try
      Loader.Download;
      Result := True;
    except
      Log('Download failed: ' + Name + ': ' + GetExceptionMessage);
      Result := False;
    end;
  finally
    Loader.Hide;
  end;
end;

procedure GetLoudMax;
var
  Zip: String;
  Ok: Boolean;
begin
  if not HasApo or FileExists(Plugins('') + '\LoudMax64.dll') then Exit;
  Zip := ExpandConstant('{tmp}\loudmax.zip');
  repeat
    Ok := Fetch('{#LoudUrl}', 'loudmax.zip', '{#LoudSha}');
    if Ok then
      try
        ExtractArchive(Zip, ExpandConstant('{tmp}\loudmax'), '', True, nil);
      except
        Log('Extract failed: ' + GetExceptionMessage);
        Ok := False;
      end;
  until Ok or (SuppressibleMsgBox('Лимитер LoudMax не скачался с сайта автора.' + #13#10#13#10 + 'Проверь интернет и нажми «Повтор». Если нажать «Отмена», программа установится без него: не будет «Выровнять речь», и голос может быть тише. Позже можно запустить установщик ещё раз.', mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY);
end;

procedure GetVc;
var
  Code: Integer;
  Ok: Boolean;
begin
  if not NeedVc then Exit;
  Ok := Fetch('{#VcUrl}', 'vc_redist.exe', '{#VcSha}') and Exec(ExpandConstant('{tmp}\vc_redist.exe'), '/install /quiet /norestart', '', SW_HIDE, ewWaitUntilTerminated, Code) and ((Code = 0) or (Code = 3010) or (Code = 1638));
  if not Ok then
    SuppressibleMsgBox('Не поставились библиотеки Microsoft Visual C++. Без них может не работать шумодав. Их можно поставить отдельно с сайта Microsoft: «Visual C++ Redistributable x64».', mbError, MB_OK, IDOK);
end;

{ Окно программы рисует WebView2. В Windows 11 он есть всегда. Файл по этой ссылке Microsoft обновляет, поэтому сумма не закреплена. }
function HasWebView: Boolean;
var
  V: String;
  Key: String;
begin
  Key := 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := (RegQueryStringValue(HKLM32, 'SOFTWARE\' + Key, 'pv', V) or RegQueryStringValue(HKCU, 'Software\' + Key, 'pv', V)) and (V <> '') and (V <> '0.0.0.0');
end;

procedure GetWebView;
var
  Code: Integer;
begin
  if HasWebView then Exit;
  if not (Fetch('{#WebUrl}', 'webview2.exe', '') and Exec(ExpandConstant('{tmp}\webview2.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Code) and HasWebView) then
    SuppressibleMsgBox('Не поставился Microsoft Edge WebView2, без него не откроется окно программы. Проверь интернет и запусти установщик ещё раз или поставь WebView2 с сайта Microsoft.', mbError, MB_OK, IDOK);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = ApoPage.ID) and not HasApo then
  begin
    MsgBox('EqualizerAPO пока не найден. Поставь его и нажми «Далее» ещё раз.', mbInformation, MB_OK);
    Result := False;
  end
  else if CurPageID = wpReady then
  begin
    GetLoudMax;
#ifndef TestRoot
    GetVc;
    GetWebView;
#endif
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
  Exe: String;
begin
  Result := '';
  Exe := ExpandConstant('{app}\{#App}.exe');
  if FileExists(Exe) and Exec(Exe, '--quit {#Extra}', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code <> 0) then
    Result := 'EqualizerAPP сейчас записывает голос. Дождись конца записи и попробуй ещё раз.';
end;

function NeedRestart: Boolean;
begin
  Result := ApoWasMissing and HasApo;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  if Step <> usPostUninstall then Exit;
#ifdef TestRoot
  Data := '{#TestRoot}\data';
#else
  Data := GetEnv('USERPROFILE') + '\EqualizerAPP';
#endif
  if DirExists(Data) and (SuppressibleMsgBox('Удалить и твои пресеты с последней записью голоса?' + #13#10#13#10 + Data, mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then
    DelTree(Data, True, True, True);
end;

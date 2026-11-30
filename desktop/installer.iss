; Inno Setup 6.3 ou mais novo. Gera output\AppMusicDJ-Setup-<versão>.exe
#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif

[Setup]
AppId={{367B7A5D-7CF7-46EB-94FE-9FD8E089D045}
AppName=AppMusicDJ
AppVersion={#AppVersion}
AppPublisher=AppMusicDJ
PrivilegesRequired=admin
DefaultDirName={localappdata}\Programs\AppMusicDJ
DefaultGroupName=AppMusicDJ
DisableProgramGroupPage=yes
OutputDir=output
OutputBaseFilename=AppMusicDJ-Setup-{#AppVersion}
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\AppMusicDJ.exe
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; Pede para fechar o app se ele estiver aberto durante a instalação/desinstalação
AppMutex=DJCrateManagerMutex
CloseApplications=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; Flags: unchecked

[Files]
Source: "dist\AppMusicDJ\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\AppMusicDJ"; Filename: "{app}\AppMusicDJ.exe"
Name: "{autodesktop}\AppMusicDJ"; Filename: "{app}\AppMusicDJ.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AppMusicDJ.exe"; Description: "Abrir o AppMusicDJ"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM AppMusicDJ.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/F /IM DJCrateManager.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := True;
end;

function InitializeUninstall(): Boolean;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM AppMusicDJ.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/F /IM DJCrateManager.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  HostsPath: String;
  HostsContent: AnsiString;
begin
  if CurStep = ssPostInstall then
  begin
    HostsPath := ExpandConstant('{sys}\drivers\etc\hosts');
    if LoadStringFromFile(HostsPath, HostsContent) then
    begin
      if Pos('appmusicdj', LowerCase(String(HostsContent))) = 0 then
      begin
        SaveStringToFile(HostsPath, #13#10 + '127.0.0.1 appmusicdj' + #13#10, True);
      end;
    end;
  end;
end;

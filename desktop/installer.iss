; Inno Setup 6.3 ou mais novo. Gera output\DJCrateManager-Setup-<versão>.exe
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{367B7A5D-7CF7-46EB-94FE-9FD8E089D045}
AppName=DJ Crate Manager
AppVersion={#AppVersion}
AppPublisher=DJ Crate Manager
; Instalação por usuário: não pede senha de administrador
PrivilegesRequired=admin
DefaultDirName={localappdata}\Programs\DJCrateManager
DefaultGroupName=DJ Crate Manager
DisableProgramGroupPage=yes
OutputDir=output
OutputBaseFilename=DJCrateManager-Setup-{#AppVersion}
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\DJCrateManager.exe
Compression=lzma2/max
SolidCompression=yes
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
Source: "dist\DJCrateManager\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\DJ Crate Manager"; Filename: "{app}\DJCrateManager.exe"
Name: "{autodesktop}\DJ Crate Manager"; Filename: "{app}\DJCrateManager.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DJCrateManager.exe"; Description: "Abrir o DJ Crate Manager"; Flags: nowait postinstall skipifsilent

[Code]
function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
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
      if Pos('djcratemanager', LowerCase(String(HostsContent))) = 0 then
      begin
        SaveStringToFile(HostsPath, #13#10 + '127.0.0.1 djcratemanager' + #13#10, True);
      end;
    end;
  end;
end;
; Script generated for Inno Setup 6
; PhonePC Remote Windows Setup Installer

#define MyAppName "PhonePC Remote"
#define MyAppVersion "2.3.0"
#define MyAppPublisher "PhonePC Remote"
#define MyAppURL "https://github.com/TM-TOMATO/PhonePC-Remote"
#define MyAppExeName "PhonePC_Remote.exe"

[Setup]
AppId={{C6B4E5F1-8B2A-4D78-9F31-56A8F08C23B9}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DisableProgramGroupPage=yes
DefaultGroupName={#MyAppName}
OutputDir=.
OutputBaseFilename=PhonePC_Remote_v{#MyAppVersion}_Setup
SetupIconFile=app.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
; "yes" would give up when the running app does not close in time
CloseApplications=force
RestartApplications=no
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
korean.AutoStart=Windows를 시작할 때 자동 실행 (트레이에서 대기)
english.AutoStart=Start with Windows (waits in the notification area)
korean.AutoStartGroup=자동 실행:
english.AutoStartGroup=Autostart:

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
; Without it the PC cannot be reached from outside after it was restarted, until somebody starts the app
Name: "autostart"; Description: "{cm:AutoStart}"; GroupDescription: "{cm:AutoStartGroup}"; Flags: unchecked

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PhonePC Remote"; ValueData: """{app}\{#MyAppExeName}"" --tray"; Flags: uninsdeletevalue; Tasks: autostart

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme skipifsourcedoesntexist

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

; The app keeps running in the notification area, so it is usually still open when it is removed
[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#MyAppExeName}"; Flags: runhidden; RunOnceId: "StopPhonePCRemote"
; Also when the autostart entry was not made by this installer
Filename: "{sys}\reg.exe"; Parameters: "delete ""HKCU\Software\Microsoft\Windows\CurrentVersion\Run"" /v ""PhonePC Remote"" /f"; Flags: runhidden; RunOnceId: "RemoveAutostart"

; Written by the app at run time. Left behind, they would give every saved phone access again after a reinstall.
; Updates do not run this section.
[UninstallDelete]
Type: files; Name: "{app}\trusted_devices.json*"
Type: files; Name: "{app}\host_config.json*"
Type: files; Name: "{app}\tunnel*.log"
Type: files; Name: "{app}\cloudflared.exe*"
Type: dirifempty; Name: "{app}"

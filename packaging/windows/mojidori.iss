; Inno Setup script for the Mojidori installer.
;
; Build the app first (pyinstaller mojidori.spec --noconfirm), then:
;
;     iscc /DAppVersion=0.3.1 packaging\windows\mojidori.iss
;
; which writes dist\Mojidori-Setup.exe.
;
; The installer needs no administrator rights: the program goes into the
; user's own Programs folder. Recordings and transcripts live in
; %USERPROFILE%\Mojidori and are never touched by installing, updating or
; uninstalling. What the app downloaded for itself (speech models, the
; graphics card library, its log) lives in %LOCALAPPDATA%\Mojidori and is
; removed by the uninstaller, which gives the disk space back.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Mojidori"
#define AppExe "Mojidori.exe"
#define AppUrl "https://github.com/0124212/Mojidori"

[Setup]
AppId={{8C1F4B0E-6E55-4E0B-9A61-3C1E7C0B8D21}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Mojidori contributors
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=Mojidori-Setup
SetupIconFile=mojidori.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; The running app holds this mutex, so Setup can ask for it to be closed.
AppMutex=MojidoriAppIsRunning
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; An update must not leave modules of the previous version behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\Mojidori\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\Mojidori"

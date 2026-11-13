; Inno Setup script for Auvren — run by packaging\build.ps1 after PyInstaller.
; Installs for the current user only (no admin prompt): Auvren keeps its data
; in %LOCALAPPDATA%\Auvren, which an uninstall leaves alone.

#define AppName "Auvren"
#define AppVersion "0.5.0"

[Setup]
AppId={{60992D01-1A3D-4906-A10F-ED3A8100C14B}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Auvren
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Auvren-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Auvren.exe
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Files]
Source: "..\dist\Auvren\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Auvren.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Auvren.exe"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\Auvren.exe"; Parameters: "--background"; Tasks: autostart

[Tasks]
Name: "desktopicon"; Description: "Put Auvren on the desktop"
Name: "autostart"; Description: "Start Auvren in the background when I sign in (so ""Hey Auvren"" always works)"

[Run]
Filename: "{app}\Auvren.exe"; Description: "Start Auvren now"; Flags: nowait postinstall skipifsilent

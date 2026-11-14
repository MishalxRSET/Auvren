; Inno Setup script for Auvren — run by packaging\build.ps1 after PyInstaller.
; Installs for the current user only (no admin prompt): Auvren keeps its data
; in %LOCALAPPDATA%\Auvren, which an uninstall leaves alone.

#define AppName "Auvren"
; build.ps1 passes /DAppVersion from version.py; this is only the fallback
; for compiling the script by hand.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppId "60992D01-1A3D-4906-A10F-ED3A8100C14B"

[Setup]
AppId={{{#AppId}}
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
; Auvren is stopped by [Code] below, cleanly; Restart Manager's own prompt
; would only ask the user to do by hand what that already did.
CloseApplications=no

[InstallDelete]
; PyInstaller's support folder is replaced whole on an upgrade: files a
; newer build no longer ships would otherwise stay beside the new ones.
Type: filesandordirs; Name: "{app}\_internal"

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
; The offline voice (Piper and one voice, ~70 MB). Auvren cannot speak
; without it, and it is a separate download, so it is offered here — ticked
; unless a voice is already installed. It plays a test sentence when done.
Filename: "{app}\auvren-cli.exe"; Parameters: "--setup voice"; \
  Description: "Download Auvren's offline voice now (about 70 MB)"; \
  StatusMsg: "Downloading Auvren's voice..."; \
  Flags: postinstall skipifsilent; Check: NeedsVoice
Filename: "{app}\Auvren.exe"; Description: "Start Auvren now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; "Start with Windows" from the tray menu writes this same shortcut; the
; uninstaller only removes what the installer itself made.
Type: files; Name: "{userstartup}\{#AppName}.lnk"

[Code]
{ The version of the Auvren being replaced, from Windows' list of
  installed programs ('' when none is installed). }
function InstalledVersion(): String;
begin
  if not RegQueryStringValue(HKCU,
      'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#AppId}}_is1',
      'DisplayVersion', Result) then
    Result := '';
end;

{ True when Version (e.g. '0.6.0') is at least Major.Minor. Compared as
  numbers: as text, '0.10.0' would sort before '0.6.0'. }
function VersionAtLeast(Version: String; Major, Minor: Integer): Boolean;
var
  P, A, B: Integer;
begin
  Result := False;
  P := Pos('.', Version);
  if P = 0 then
    exit;
  A := StrToIntDef(Copy(Version, 1, P - 1), -1);
  Delete(Version, 1, P);
  P := Pos('.', Version);
  if P > 0 then
    Version := Copy(Version, 1, P - 1);
  B := StrToIntDef(Version, -1);
  Result := (A > Major) or ((A = Major) and (B >= Minor));
end;

{ Stop a running Auvren before its files are replaced or removed. Without
  this an upgrade left the old one running: "Start Auvren now" then found it
  on the port and only opened a window on the old version. 0.6.0 and later
  shut down cleanly when asked (auvren-cli --quit); an older copy, or one
  that does not stop in time, is ended. }
procedure StopAuvren();
var
  Code: Integer;
  Cli, Version: String;
begin
  Cli := ExpandConstant('{app}\auvren-cli.exe');
  Version := InstalledVersion();
  if FileExists(Cli) and VersionAtLeast(Version, 0, 6) then
    Exec(Cli, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM Auvren.exe', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopAuvren();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopAuvren();
end;

function NeedsVoice(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{localappdata}\Auvren\data\piper\piper\piper.exe'));
end;

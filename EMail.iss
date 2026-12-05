; Inno Setup script for EMail.
; Build with:  ISCC.exe /DMyAppVersion=26.0 /DMyFileVersion=26.0.0.0 EMail.iss
; (after PyInstaller has produced dist\EMail.exe). The GitHub build passes the numbers from emailapp\version.py.

#define MyAppName "EMail"
#ifndef MyAppVersion
  #define MyAppVersion "26.0"
#endif
#ifndef MyFileVersion
  #define MyFileVersion "26.0.0.0"
#endif
#ifndef MyBuildLabel
  #define MyBuildLabel "26.0 build 0"
#endif
#define MyAppPublisher "Luis Nunez"
#define MyAppExeName "EMail.exe"

[Setup]
AppId={{4E7C2A91-6B3D-4F58-A0E2-9C1D7B5E3F60}
AppName={#MyAppName}
AppVersion={#MyBuildLabel}
AppVerName={#MyAppName} {#MyBuildLabel}
VersionInfoVersion={#MyFileVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL=https://github.com/deejaymnunez/EMail
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
SetupIconFile=EMail.ico
OutputDir=installer
OutputBaseFilename=EMailSetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
LicenseFile=LICENSE
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "mailto"; Description: "Use EMail for email links (mailto:)"; GroupDescription: "Default mail program:"; Flags: unchecked

[InstallDelete]
; Earlier builds were a single EMail.exe; the folder build replaces it.
Type: files; Name: "{app}\EMail.exe"

[Files]
Source: "dist\EMail\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Lets Windows offer EMail for mailto: links (Settings > Apps > Default apps).
Root: HKLM; Subkey: "Software\Clients\Mail\EMail"; ValueType: string; ValueName: ""; ValueData: "EMail"; Flags: uninsdeletekey; Tasks: mailto
Root: HKLM; Subkey: "Software\Clients\Mail\EMail\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "EMail"; Tasks: mailto
Root: HKLM; Subkey: "Software\Clients\Mail\EMail\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "Mail, calendar and people, built for screen readers"; Tasks: mailto
Root: HKLM; Subkey: "Software\Clients\Mail\EMail\Capabilities\URLAssociations"; ValueType: string; ValueName: "mailto"; ValueData: "EMail.mailto"; Tasks: mailto
Root: HKLM; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "EMail"; ValueData: "Software\Clients\Mail\EMail\Capabilities"; Flags: uninsdeletevalue; Tasks: mailto
Root: HKLM; Subkey: "Software\Classes\EMail.mailto"; ValueType: string; ValueName: ""; ValueData: "URL:MailTo Protocol"; Flags: uninsdeletekey; Tasks: mailto
Root: HKLM; Subkey: "Software\Classes\EMail.mailto\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: mailto

; Your mail, accounts and settings are kept in %APPDATA%\EMail, so updates and reinstalls keep them.

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Close EMail if it's running in the system tray, and stop it starting with Windows.
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im {#MyAppExeName}"; Flags: runhidden; RunOnceId: "CloseEMail"
Filename: "{sys}\reg.exe"; Parameters: "delete HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v EMail /f"; Flags: runhidden; RunOnceId: "RemoveStartup"

[Code]
// EMail may be running in the system tray; close it so the update can replace its files.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /im {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(500);
  Result := '';
end;

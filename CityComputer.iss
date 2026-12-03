#define AppName "Auto Print"
#define AppVersion "1.3.0"
#define AppBuildDir "dist\AutoPrint-2026-12-03\AutoPrint"

[Setup]
AppId={{8D6B4F2C-19E1-4F3A-9C3E-71A9D3F54101}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Auto Print
DefaultDirName={autopf}\City Computer
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\AutoPrint.exe
SetupIconFile=assets\city_computer.ico
OutputDir=installer_output
OutputBaseFilename=AutoPrint_Setup
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion=1.3.0
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "firewall"; Description: "Allow shop Wi-Fi devices through Windows Firewall"; GroupDescription: "Network access:"

[Files]
Source: "{#AppBuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Auto Print"; Filename: "{app}\AutoPrint.exe"
Name: "{autodesktop}\Auto Print"; Filename: "{app}\AutoPrint.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AutoPrint.exe"; Description: "Launch Auto Print"; Flags: postinstall nowait skipifsilent
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Remove-NetFirewallRule -DisplayName 'City Computer Print Server' -ErrorAction SilentlyContinue; if (-not (Get-NetFirewallRule -DisplayName 'Auto Print Print Server' -ErrorAction SilentlyContinue)) {{ New-NetFirewallRule -DisplayName 'Auto Print Print Server' -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow -Profile Private }}"""; Flags: runhidden waituntilterminated; Tasks: firewall

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Remove-NetFirewallRule -DisplayName 'Auto Print Print Server' -ErrorAction SilentlyContinue; Remove-NetFirewallRule -DisplayName 'City Computer Print Server' -ErrorAction SilentlyContinue"""; Flags: runhidden waituntilterminated
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'City Computer' -ErrorAction SilentlyContinue"""; Flags: runhidden waituntilterminated
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'Auto Print' -ErrorAction SilentlyContinue"""; Flags: runhidden waituntilterminated

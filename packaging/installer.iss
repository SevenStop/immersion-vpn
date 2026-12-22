; Build the app with PyInstaller first, then compile this with Inno Setup 6.4 or newer:
;   iscc /DAppVersion=0.9.0 packaging\installer.iss
#ifndef AppVersion
  #define AppVersion "0.9.0"
#endif

; To update OpenVPN, change the address and the SHA-256 of the new file together.
#define OpenVpnUrl "https://swupdate.openvpn.org/community/releases/OpenVPN-2.7.10-I001-amd64.msi"
#define OpenVpnHash "77b20c83628280422ca04d8979ff61e5871592283231b258eec63afd1e8f3bc3"

[Setup]
AppId={{6E0C5B0E-9C0B-4B0E-8B57-2C1D7B5C2A41}
AppName=Immersion VPN
AppVersion={#AppVersion}
DefaultDirName={autopf}\Immersion VPN
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=ImmersionVPN-Setup-{#AppVersion}
SetupIconFile=immersionvpn.ico
UninstallDisplayIcon={app}\ImmersionVPN.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\ImmersionVPN\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Immersion VPN"; Filename: "{app}\ImmersionVPN.exe"
Name: "{autodesktop}\Immersion VPN"; Filename: "{app}\ImmersionVPN.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ImmersionVPN.exe"; Description: "Open Immersion VPN"; Flags: postinstall nowait skipifsilent
; An update from inside the app runs silently, and starts the new version when done.
Filename: "{app}\ImmersionVPN.exe"; Flags: nowait runasoriginaluser; Check: WizardSilent

[UninstallRun]
; The kill switch's firewall rule, in case the app could not remove it. See killswitch.py.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Immersion VPN - block traffic outside the VPN"""; Flags: runhidden; RunOnceId: "KillSwitch"

[Code]
function OpenVpnInstalled: Boolean;
var
  Path: String;
begin
  Result := RegQueryStringValue(HKLM64, 'SOFTWARE\OpenVPN', 'exe_path', Path) and FileExists(Path);
end;

{ Adds OpenVPN if it is missing. If that fails, the app itself explains what to do. }
procedure InstallOpenVpn;
var
  Code: Integer;
  Problem: String;
begin
  Problem := '';
  WizardForm.StatusLabel.Caption := 'Downloading and installing OpenVPN...';
  try
    DownloadTemporaryFile('{#OpenVpnUrl}', 'openvpn.msi', '{#OpenVpnHash}', nil);
    if not Exec('msiexec.exe', '/i "' + ExpandConstant('{tmp}\openvpn.msi') + '" /qb /norestart',
                '', SW_SHOW, ewWaitUntilTerminated, Code) then
      Problem := SysErrorMessage(Code)
    else if (Code <> 0) and (Code <> 3010) then
      Problem := 'Windows Installer error ' + IntToStr(Code);
  except
    Problem := GetExceptionMessage;
  end;
  if Problem <> '' then
    SuppressibleMsgBox('OpenVPN could not be installed, and Immersion VPN needs it to connect.' + #13#10#13#10 +
      Problem + #13#10#13#10 + 'You can install it yourself from openvpn.net/community-downloads.',
      mbError, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not OpenVpnInstalled then
    InstallOpenVpn;
end;

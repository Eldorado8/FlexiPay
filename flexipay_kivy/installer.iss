#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{F39DFE94-972A-4C0E-A619-CDB9D9FDE6E2}
AppName=Flexi Pay
AppVersion={#AppVersion}
AppPublisher=Eldorado8
DefaultDirName={localappdata}\Programs\FlexiPay
DefaultGroupName=Flexi Pay
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=FlexiPay-Setup
SetupIconFile=..\build\flexipay.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=FlexiPay.exe
RestartApplications=no
Uninstallable=yes
UninstallDisplayIcon={app}\FlexiPay.exe

[Files]
Source: "..\dist\FlexiPay\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build\flexipay.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Flexi Pay"; Filename: "{app}\FlexiPay.exe"; IconFilename: "{app}\flexipay.ico"
Name: "{autodesktop}\Flexi Pay"; Filename: "{app}\FlexiPay.exe"; IconFilename: "{app}\flexipay.ico"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Run]
Filename: "{app}\FlexiPay.exe"; Description: "Launch Flexi Pay"; Flags: nowait postinstall

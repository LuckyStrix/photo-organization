; The Windows installer. It installs for one person, so it needs no administrator password.
[Setup]
AppId={{6E0B0F0C-5E0B-4B53-9C1B-7D3C1F6E2A41}
AppName=Photo Organizer
AppVersion={#Version}
AppPublisher=Photo Organizer contributors
AppPublisherURL=https://github.com/LuckyStrix/photo-organization
DefaultDirName={autopf}\Photo Organizer
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\Photo Organizer.exe
WizardStyle=modern
SourceDir=.
OutputDir=..\dist
OutputBaseFilename=Photo-Organizer-Setup-{#Version}

[Tasks]
Name: desktopicon; Description: "Put an icon on the desktop"

; Clears out the previous version's parts. Photos and libraries are never kept here.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Photo Organizer\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Photo Organizer"; Filename: "{app}\Photo Organizer.exe"
Name: "{autodesktop}\Photo Organizer"; Filename: "{app}\Photo Organizer.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Photo Organizer.exe"; Description: "Open Photo Organizer"; Flags: nowait postinstall skipifsilent

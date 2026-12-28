$ErrorActionPreference='Stop'
$d="$env:LOCALAPPDATA\WorkspaceAI"
$pg="$d\postgres"
if(Test-Path $pg){throw 'Exists'}
New-Item -ItemType Directory -Path $pg | Out-Null
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $pg /inheritance:r /grant:r "*$($sid):(OI)(CI)F" "*S-1-5-18:(OI)(CI)F"
if(!(Get-Acl $pg).AreAccessRulesProtected -or (Get-Acl $pg).Access.Count -ne 2){throw 'ACL check failed'}
foreach($i in 'secrets','backups','recovery'){New-Item -ItemType Directory -Path "$pg\$i" | Out-Null}
